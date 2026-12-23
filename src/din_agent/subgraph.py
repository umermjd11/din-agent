"""Read DIN protocol data from the DevNet subgraph (The Graph), when one is configured.

Same opt-in rule as dincli's `dinrep` commands: set DIN_SUBGRAPH_URL, with no
default. A subgraph indexes one deployment and queries carry no network filter,
so a guessed default could silently answer for the wrong chain.
"""

import os
import time

import httpx

from din_agent import chain

TIMEOUT_S = 10
# A subgraph can stall (e.g. its RPC provider rate-limits it) while still reporting
# itself "synced". Treat data older than this as stale and let callers fall back.
MAX_LAG_S = int(os.environ.get("DIN_SUBGRAPH_MAX_LAG_S", "600"))
# The same check against the chain itself: how many blocks the subgraph may trail the
# chain head an RPC node reports. 300 blocks is about 10 minutes on Optimism Sepolia (2 s blocks).
MAX_LAG_BLOCKS = int(os.environ.get("DIN_SUBGRAPH_MAX_LAG_BLOCKS", "300"))

# GIstates enum from foundry/src/DINShared.sol (develop, DevNet 2.0), indexed by uint8 value.
# tests/test_gi_states.py fails when this drifts from DevNet.
GI_STATES = [
    "AwaitingDINTaskAuditorToBeSet", "AwaitingDINTaskCoordinatorAsSlasher",
    "AwaitingDINTaskAuditorAsSlasher", "AwaitingGenesisModel", "GenesisModelCreated",
    "GIstarted", "DINaggregatorsRegistrationStarted", "DINaggregatorsRegistrationClosed",
    "DINauditorsRegistrationStarted", "DINauditorsRegistrationClosed", "LMSstarted",
    "LMSclosed", "AuditSeedLocked", "AuditorsBatchesCreated", "AuditTestDataAssigned",
    "LMSevaluationStarted", "LMSevaluationRevealStarted", "LMSevaluationClosed",
    "AggSeedLocked", "T1nT2Bcreated", "T1AggregationStarted", "T1AggregationRevealStarted",
    "T1AggregationDone", "T2AggregationStarted", "T2AggregationRevealStarted",
    "T2AggregationDone", "AuditorsSlashed", "AggregatorsSlashed", "GIended",
]


class SubgraphUnavailable(RuntimeError):
    """No subgraph configured, or the query failed. Callers may fall back to dincli."""


def url() -> str | None:
    return os.environ.get("DIN_SUBGRAPH_URL", "").strip() or None


def indexed_network() -> str | None:
    """The dincli network name the subgraph indexes (DIN_SUBGRAPH_NETWORK), if set."""
    return os.environ.get("DIN_SUBGRAPH_NETWORK", "").strip() or None


def check_network(network: str | None) -> None:
    """A subgraph indexes one network, and queries carry no network filter. If the
    caller names a network, use the subgraph only when DIN_SUBGRAPH_NETWORK says it
    indexes that one; otherwise raise so the caller falls back to dincli."""
    if network is None or url() is None:  # no subgraph: let the query report why
        return
    indexed = indexed_network()
    if indexed != network:
        where = repr(indexed) if indexed else "an unnamed network (set DIN_SUBGRAPH_NETWORK)"
        raise SubgraphUnavailable(f"network {network!r} requested, but the subgraph is set for {where}")


def state_name(value: int) -> str:
    return GI_STATES[value] if 0 <= value < len(GI_STATES) else f"unknown({value})"


def query(gql: str, variables: dict | None = None) -> dict:
    endpoint = url()
    if endpoint is None:
        raise SubgraphUnavailable("DIN_SUBGRAPH_URL is not set")
    try:
        resp = httpx.post(endpoint, json={"query": gql, "variables": variables or {}},
                          timeout=TIMEOUT_S)
        resp.raise_for_status()
        body = resp.json()
    except (httpx.HTTPError, ValueError) as e:
        raise SubgraphUnavailable(f"subgraph request failed: {e}") from e
    if body.get("errors"):
        raise SubgraphUnavailable(f"subgraph error: {body['errors'][0].get('message', body['errors'])}")
    return body.get("data") or {}


def check_fresh(data: dict, now: float | None = None) -> str:
    """Raise SubgraphUnavailable if the indexed block is older than MAX_LAG_S.
    Returns a short freshness note for the answer."""
    block = (data.get("_meta") or {}).get("block") or {}
    ts, number = block.get("timestamp"), block.get("number", "?")
    if ts is None:
        raise SubgraphUnavailable("subgraph did not report its indexed block time")
    lag = int((now or time.time()) - int(ts))
    if lag > MAX_LAG_S:
        raise SubgraphUnavailable(
            f"subgraph is stale: indexed up to block {number}, {lag // 60} min behind "
            f"(limit {MAX_LAG_S // 60} min)"
        )
    # The time above still comes from the indexer's own data. Ask the chain for its head
    # too, so the lag is measured without trusting the indexer at all.
    try:
        head = chain.head_block()
    except chain.ChainUnavailable as e:
        return f"indexed up to block {number} ({max(lag, 0)} s ago; chain head not checked: {e})"
    behind = head - int(number)
    if behind > MAX_LAG_BLOCKS:
        raise SubgraphUnavailable(
            f"subgraph is stale: indexed up to block {number}, {behind} blocks behind the chain "
            f"head {head} (limit {MAX_LAG_BLOCKS})"
        )
    return f"indexed up to block {number}, chain head {head} ({max(behind, 0)} blocks behind)"


_GI_FIELDS = "gi currentState ended globalModelCID startedAtTimestamp endedAtTimestamp"


def gi_state(model_id: int, gi: int | None) -> str:
    """Latest (or given) GI of a model, as readable text. Raises SubgraphUnavailable
    when the subgraph can't answer, including when it hasn't indexed that model/GI."""
    gi_filter = "where: {gi: $gi}" if gi is not None else "orderBy: gi, orderDirection: desc, first: 1"
    gql = f"""query($modelId: BigInt!{", $gi: BigInt!" if gi is not None else ""}) {{
      _meta {{ block {{ number timestamp }} }}
      models(where: {{modelId: $modelId}}) {{ disabled globalIterations({gi_filter}) {{ {_GI_FIELDS} }} }}
    }}"""
    variables = {"modelId": str(model_id)} | ({"gi": str(gi)} if gi is not None else {})
    data = query(gql, variables)
    fresh = check_fresh(data)

    models = data.get("models") or []
    if not models:
        raise SubgraphUnavailable(f"model {model_id} not found in the subgraph")
    gis = models[0].get("globalIterations") or []
    if not gis:
        raise SubgraphUnavailable(f"no GI {'' if gi is None else gi} indexed for model {model_id}")

    g = gis[0]
    lines = [
        f"Model {model_id}, GI {g['gi']}: state {g['currentState']} = {state_name(int(g['currentState']))}",
        f"ended: {'yes' if g['ended'] else 'no'}"
        + (f", new global model CID: {g['globalModelCID']}" if g.get("globalModelCID") else ""),
    ]
    if models[0].get("disabled"):
        lines.append("note: this model is disabled (no new GIs can start)")
    lines.append(f"source: subgraph, {fresh}")
    return "\n".join(lines)


def list_models(limit: int = 20) -> str:
    data = query(
        """query($first: Int!) {
          _meta { block { number timestamp } }
          models(first: $first, orderBy: createdAtTimestamp, orderDirection: desc) {
            modelId owner isOpenSource disabled
            globalIterations(orderBy: gi, orderDirection: desc, first: 1) { gi currentState }
          }
        }""",
        {"first": limit},
    )
    fresh = check_fresh(data)
    models = data.get("models") or []
    if not models:
        return f"No models registered (source: subgraph, {fresh})."
    rows = []
    for m in models:
        last = (m.get("globalIterations") or [None])[0]
        gi = f"GI {last['gi']} {state_name(int(last['currentState']))}" if last else "no GI yet"
        flags = ", ".join(f for f, on in [("open-source", m["isOpenSource"]), ("disabled", m["disabled"])] if on)
        rows.append(f"- model {m['modelId']} (owner {m['owner']}{', ' + flags if flags else ''}): {gi}")
    return "\n".join(rows + [f"source: subgraph, {fresh}"])


def gi_participants(model_id: int, gi: int | None) -> str:
    """Who took part in a GI: registered aggregators and auditors, auditor batches with
    the auditors that submitted scores, and the clients' local model submissions."""
    gi_filter = "where: {gi: $gi}" if gi is not None else "orderBy: gi, orderDirection: desc, first: 1"
    gql = f"""query($modelId: BigInt!{", $gi: BigInt!" if gi is not None else ""}) {{
      _meta {{ block {{ number timestamp }} }}
      models(where: {{modelId: $modelId}}) {{ globalIterations({gi_filter}) {{
        gi currentState
        aggregatorRegistrations(first: 1000) {{ validator }}
        auditorRegistrations(first: 1000) {{ auditor }}
        auditBatches(first: 1000, orderBy: batchId) {{
          batchId
          scoreCommitments(first: 1000) {{ auditor revealed }}
          scoreSubmissions(first: 1000) {{ auditor }}
        }}
        localModelSubmissions(first: 1000, orderBy: modelIndex) {{
          modelIndex client eligible approved finalAvgScore }}
      }} }}
    }}"""
    variables = {"modelId": str(model_id)} | ({"gi": str(gi)} if gi is not None else {})
    data = query(gql, variables)
    fresh = check_fresh(data)

    models = data.get("models") or []
    gis = (models[0].get("globalIterations") or []) if models else []
    if not gis:
        raise SubgraphUnavailable(f"no GI {'' if gi is None else gi} indexed for model {model_id}")
    g = gis[0]

    aggregators = [r["validator"] for r in g["aggregatorRegistrations"]]
    auditors = [r["auditor"] for r in g["auditorRegistrations"]]
    batches = g["auditBatches"]
    submissions = g["localModelSubmissions"]
    committed_by = {c["auditor"] for b in batches for c in b.get("scoreCommitments", [])}
    revealed_by = {c["auditor"] for b in batches for c in b.get("scoreCommitments", []) if c["revealed"]}
    scored_by = {s["auditor"] for b in batches for s in b["scoreSubmissions"]}

    def batch_line(b: dict) -> str:
        committed = {c["auditor"] for c in b.get("scoreCommitments", [])}
        revealed = {c["auditor"] for c in b.get("scoreCommitments", []) if c["revealed"]}
        scored = {s["auditor"] for s in b["scoreSubmissions"]}
        return (f"  - batch {b['batchId']}: {len(committed)} auditor(s) committed, "
                f"{len(revealed)} revealed, {len(scored)} with recorded scores")

    lines = [
        f"Model {model_id}, GI {g['gi']} (state {g['currentState']} = {state_name(int(g['currentState']))})",
        f"Aggregators registered: {len(aggregators)}",
        *[f"  - {a}" for a in aggregators],
        f"Auditors registered: {len(auditors)}",
        *[f"  - {a}" for a in auditors],
        f"Auditor batches: {len(batches)}",
        *[batch_line(b) for b in batches],
        "Scoring is commit-reveal: auditors first commit a hash of their scores, then reveal them.",
        (
            f"Auditors who committed scores: {len(committed_by)} of {len(auditors)}; "
            f"revealed: {len(revealed_by)}; with recorded scores: {len(scored_by)}"
        ),
        f"Local models submitted by clients: {len(submissions)}",
        *[f"  - model {s['modelIndex']} from {s['client']}: eligible={s['eligible']}, "
          f"approved={s['approved']}, final avg score={s['finalAvgScore']}" for s in submissions],
        f"source: subgraph, {fresh}",
    ]
    return "\n".join(lines)


def my_status(address: str, model_id: int, gi: int | None) -> str:
    """Show one address's roles, batch assignments, submissions, and commit/reveal state."""
    address = address.lower()
    latest = "orderBy: gi, orderDirection: desc, first: 1"
    gi_filter = "where: {gi: $gi}" if gi is not None else latest
    gi_type = ", $gi: BigInt!" if gi is not None else ""

    def fetch(include_batch_members: bool) -> tuple[dict, str]:
        auditor_members = "auditors" if include_batch_members else ""
        aggregator_members = "aggregators" if include_batch_members else ""
        gql = f"""query($modelId: BigInt!, $address: Bytes!{gi_type}) {{
          _meta {{ block {{ number timestamp }} }}
          models(where: {{modelId: $modelId}}) {{
            owner
            globalIterations({gi_filter}) {{
              gi currentState ended
              aggregatorRegistrations(where: {{validator: $address}}) {{ validator }}
              auditorRegistrations(where: {{auditor: $address}}) {{ auditor }}
              localModelSubmissions(where: {{client: $address}}) {{
                modelIndex modelCID eligible approved finalAvgScore
              }}
              auditBatches(first: 1000, orderBy: batchId) {{
                batchId {auditor_members}
                scoreCommitments(where: {{auditor: $address}}) {{ modelIndex revealed }}
              }}
              tier1Batches(first: 1000, orderBy: batchId) {{
                batchId {aggregator_members}
                t1Submissions(where: {{aggregator: $address}}) {{ aggregator }}
              }}
              tier2Batches(first: 1000) {{
                {aggregator_members}
                t2Submissions(where: {{aggregator: $address}}) {{ aggregator }}
              }}
              t1AggregationCommitments(where: {{aggregator: $address}}) {{
                tier1Batch {{ batchId }}
              }}
              t2AggregationCommitments(where: {{aggregator: $address}}) {{ id }}
            }}
          }}
        }}"""
        variables = {"modelId": str(model_id), "address": address} | (
            {"gi": str(gi)} if gi is not None else {}
        )
        data = query(gql, variables)
        return data, check_fresh(data)

    try:
        data, fresh = fetch(True)
        batch_data_available = True
    except SubgraphUnavailable as e:
        # Older DevNet subgraphs have the registration and submission entities but
        # not the batch-member fields. Keep the useful status and say that assignments
        # cannot be determined instead of treating the missing fields as empty.
        if "Cannot query field" not in str(e) or not any(
            field in str(e) for field in ('"auditors"', '"aggregators"')
        ):
            raise
        data, fresh = fetch(False)
        batch_data_available = False

    models = data.get("models") or []
    if not models:
        raise SubgraphUnavailable(f"model {model_id} not found in the subgraph")
    model = models[0]
    gis = model.get("globalIterations") or []
    if not gis:
        raise SubgraphUnavailable(f"no GI {'' if gi is None else gi} indexed for model {model_id}")
    iteration = gis[0]

    def has_address(values: list[dict], field: str) -> bool:
        return any((value.get(field) or "").lower() == address for value in values)

    aggregator_registered = has_address(iteration.get("aggregatorRegistrations") or [], "validator")
    auditor_registered = has_address(iteration.get("auditorRegistrations") or [], "auditor")
    owner = (model.get("owner") or "").lower() == address
    submissions = iteration.get("localModelSubmissions") or []
    audit_batches = iteration.get("auditBatches") or []
    t1_batches = iteration.get("tier1Batches") or []
    t2_batches = iteration.get("tier2Batches") or []
    audit_commits = [
        (b, c) for b in audit_batches for c in b.get("scoreCommitments") or []
    ]
    t1_committed = {
        str((c.get("tier1Batch") or {}).get("batchId"))
        for c in iteration.get("t1AggregationCommitments") or []
    }
    t2_committed = bool(iteration.get("t2AggregationCommitments"))
    audit_assignments = [
        b for b in audit_batches
        if any((member or "").lower() == address for member in (b.get("auditors") or []))
    ]
    t1_assignments = [
        b for b in t1_batches
        if any((member or "").lower() == address for member in (b.get("aggregators") or []))
    ]
    t2_assignments = [
        b for b in t2_batches
        if any((member or "").lower() == address for member in (b.get("aggregators") or []))
    ]

    roles = []
    if owner:
        roles.append("model owner")
    if aggregator_registered or t1_assignments or t2_assignments or t1_committed or t2_committed:
        roles.append("aggregator")
    if auditor_registered or audit_assignments or audit_commits:
        roles.append("auditor")
    if submissions:
        roles.append("client")

    lines = [
        (
            f"Address {address}, model {model_id}, GI {iteration['gi']} "
            f"(state {iteration['currentState']} = {state_name(int(iteration['currentState']))})"
        ),
        f"Roles: {', '.join(roles) if roles else 'none recorded'}",
        f"Model owner: {'yes' if owner else 'no'}",
        f"Aggregator registered: {'yes' if aggregator_registered else 'no'}",
        f"Auditor registered: {'yes' if auditor_registered else 'no'}",
    ]

    if batch_data_available:
        if any(b.get("auditors") is None for b in audit_batches):
            lines.append("Assigned audit batch: unknown (batch membership was not indexed)")
        else:
            ids = ", ".join(str(b["batchId"]) for b in audit_assignments) or "none"
            lines.append(f"Assigned audit batch(es): {ids}")
        if any(b.get("aggregators") is None for b in [*t1_batches, *t2_batches]):
            lines.append("Assigned aggregation batch: unknown (batch membership was not indexed)")
        else:
            t1_ids = ", ".join(str(b["batchId"]) for b in t1_assignments) or "none"
            t2_ids = ", ".join(str(b.get("batchId", 0)) for b in t2_assignments) or "none"
            lines.append(f"Assigned T1 batch(es): {t1_ids}; T2 batch(es): {t2_ids}")
    else:
        lines.append("Assigned batch(es): unavailable (DevNet subgraph does not index batch membership)")

    lines.append(
        "Client submitted: "
        + ("yes (local model index(es): " + ", ".join(str(s["modelIndex"]) for s in submissions) + ")"
           if submissions else "no")
    )
    audit_progress = [
        f"batch {b['batchId']} model {c['modelIndex']}: "
        f"{'revealed' if c['revealed'] else 'committed, not revealed'}"
        for b, c in audit_commits
    ]
    lines.append(
        "Audit score commit/reveal: "
        + ("; ".join(audit_progress) if audit_progress else "no commitment recorded")
    )
    t1_progress = []
    t1_activity = t1_assignments if batch_data_available else t1_batches
    for batch in t1_activity:
        batch_id = str(batch["batchId"])
        revealed = bool(batch.get("t1Submissions"))
        t1_progress.append(
            f"T1 batch {batch_id}: "
            f"{'committed' if batch_id in t1_committed else 'not committed'}, "
            f"{'revealed' if revealed else 'not revealed'}"
        )
    t2_progress = [
        "T2 batch 0: "
        + ("committed" if t2_committed else "not committed")
        + (", revealed" if batch.get("t2Submissions") else ", not revealed")
        for batch in (t2_assignments if batch_data_available else t2_batches)
    ]
    agg_progress = t1_progress + t2_progress
    lines.append(
        "Aggregation commit/reveal: "
        + (
            "; ".join(agg_progress)
            if agg_progress
            else (
                "batch assignment unavailable; no activity observed"
                if not batch_data_available
                else "no assigned aggregation batch"
            )
        )
    )
    lines.append(f"source: subgraph, {fresh}")
    return "\n".join(lines)
