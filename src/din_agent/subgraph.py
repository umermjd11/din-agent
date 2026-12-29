"""Read DIN protocol data from the DevNet subgraph (The Graph), when one is configured.

Same opt-in rule as dincli's `dinrep` commands: set DIN_SUBGRAPH_URL (for the
default `local` target) or DIN_SUBGRAPH_LIVE_URL (with DIN_SUBGRAPH_TARGET=live),
with no default URL. A subgraph indexes one deployment and queries carry no
network filter, so a guessed default could silently answer for the wrong chain.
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


_TARGET_ENV = {
    "local": "DIN_SUBGRAPH_URL",
    "live": "DIN_SUBGRAPH_LIVE_URL",
}


def target() -> str:
    """Active subgraph target from DIN_SUBGRAPH_TARGET ('local' or 'live'; default 'local')."""
    raw = os.environ.get("DIN_SUBGRAPH_TARGET", "").strip().lower()
    if not raw:
        return "local"
    if raw not in _TARGET_ENV:
        raise SubgraphUnavailable(
            f"unknown DIN_SUBGRAPH_TARGET {raw!r}; use 'local' or 'live'"
        )
    return raw


def url_env_name() -> str:
    """Environment variable holding the active target's subgraph endpoint URL."""
    return _TARGET_ENV[target()]


def url() -> str | None:
    return os.environ.get(url_env_name(), "").strip() or None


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
    env_name = url_env_name()
    endpoint = os.environ.get(env_name, "").strip() or None
    if endpoint is None:
        raise SubgraphUnavailable(f"{env_name} is not set")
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
    active = target()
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
    lines.append(f"source: subgraph ({active}), {fresh}")
    return "\n".join(lines)


def list_models(limit: int = 20) -> str:
    active = target()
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
        return f"No models registered (source: subgraph ({active}), {fresh})."
    rows = []
    for m in models:
        last = (m.get("globalIterations") or [None])[0]
        gi = f"GI {last['gi']} {state_name(int(last['currentState']))}" if last else "no GI yet"
        flags = ", ".join(f for f, on in [("open-source", m["isOpenSource"]), ("disabled", m["disabled"])] if on)
        rows.append(f"- model {m['modelId']} (owner {m['owner']}{', ' + flags if flags else ''}): {gi}")
    return "\n".join(rows + [f"source: subgraph ({active}), {fresh}"])


def model_info(model_id: int) -> str:
    """Per-model metadata and contract addresses from the subgraph.

    Note: the subgraph indexes manifestCID as a raw bytes32 digest (without the IPFS
    multicodec) and does not index the genesis model CID; dincli `task explore` returns both.
    """
    active = target()
    data = query(
        """query($modelId: BigInt!) {
          _meta { block { number timestamp } }
          models(where: {modelId: $modelId}) {
            modelId owner isOpenSource disabled manifestCID
            taskCoordinator taskAuditor
            createdAtBlock createdAtTimestamp
            globalIterations(orderBy: gi, orderDirection: desc, first: 1) {
              gi currentState ended
            }
          }
        }""",
        {"modelId": str(model_id)},
    )
    fresh = check_fresh(data)
    models = data.get("models") or []
    if not models:
        raise SubgraphUnavailable(f"model {model_id} not found in the subgraph")
    m = models[0]
    flags = [
        "open-source" if m["isOpenSource"] else "private",
        "disabled" if m["disabled"] else "enabled",
    ]
    last = (m.get("globalIterations") or [None])[0]
    if last:
        gi_line = (
            f"GI {last['gi']} (state {last['currentState']} = "
            f"{state_name(int(last['currentState']))}, "
            f"ended: {'yes' if last['ended'] else 'no'})"
        )
    else:
        gi_line = "none yet"
    lines = [
        f"Model {m['modelId']} ({', '.join(flags)})",
        f"owner: {m['owner']}",
        f"task coordinator: {m['taskCoordinator']}",
        f"task auditor: {m['taskAuditor']}",
        f"manifest CID (bytes32 digest): {m['manifestCID']}",
        "genesis model CID: not indexed by the subgraph (only dincli `task explore` reports it)",
        f"created at: block {m['createdAtBlock']} (timestamp {m['createdAtTimestamp']})",
        f"latest GI: {gi_line}",
        f"source: subgraph ({active}), {fresh}",
    ]
    return "\n".join(lines)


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
    active = target()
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
    all_commitments = [c for b in batches for c in b.get("scoreCommitments", [])]
    all_score_subs = [s for b in batches for s in b["scoreSubmissions"]]
    committed_by = {c["auditor"] for c in all_commitments}
    revealed_by = {c["auditor"] for c in all_commitments if c["revealed"]}
    partial_by = revealed_by & {c["auditor"] for c in all_commitments if not c["revealed"]}
    scored_by = {s["auditor"] for s in all_score_subs}
    total_scores_revealed = sum(1 for c in all_commitments if c["revealed"])
    partial_summary = f" ({len(partial_by)} partial)" if partial_by else ""

    def batch_line(b: dict) -> str:
        commitments = b.get("scoreCommitments", [])
        score_subs = b["scoreSubmissions"]
        committed = {c["auditor"] for c in commitments}
        revealed = {c["auditor"] for c in commitments if c["revealed"]}
        partial = revealed & {c["auditor"] for c in commitments if not c["revealed"]}
        scored = {s["auditor"] for s in score_subs}
        scores_revealed = sum(1 for c in commitments if c["revealed"])
        partial_note = f" ({len(partial)} partial)" if partial else ""
        return (
            f"  - batch {b['batchId']}: {len(committed)} auditor(s) committed, "
            f"{len(revealed)} revealed{partial_note}, {len(scored)} with recorded scores "
            f"({scores_revealed}/{len(commitments)} score(s) revealed, {len(score_subs)} recorded)"
        )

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
            f"revealed: {len(revealed_by)}{partial_summary}; with recorded scores: {len(scored_by)}"
        ),
        (
            f"Individual scores (one per auditor per model): "
            f"{total_scores_revealed} of {len(all_commitments)} committed score(s) revealed; "
            f"{len(all_score_subs)} recorded"
        ),
        f"Local models submitted by clients: {len(submissions)}",
        *[f"  - model {s['modelIndex']} from {s['client']}: eligible={s['eligible']}, "
          f"approved={s['approved']}, final avg score={s['finalAvgScore']}" for s in submissions],
        f"source: subgraph ({active}), {fresh}",
    ]
    return "\n".join(lines)
