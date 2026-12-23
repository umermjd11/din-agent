import time

import httpx
import pytest

from din_agent import server, subgraph
from din_agent.subgraph import SubgraphUnavailable

URL = "http://graph.test/subgraphs/name/din-protocol/graphql"


@pytest.fixture
def graph(monkeypatch):
    """Point DIN_SUBGRAPH_URL at a fake endpoint; tests set `graph.reply` and read `graph.sent`."""
    monkeypatch.setenv("DIN_SUBGRAPH_URL", URL)

    class Fake:
        def __init__(self) -> None:
            self.reply: dict | Exception = {"data": {}}
            self.sent: list[dict] = []

    fake = Fake()

    def post(url, json, timeout):
        assert url == URL
        fake.sent.append(json)
        if isinstance(fake.reply, Exception):
            raise fake.reply
        return httpx.Response(200, json=fake.reply, request=httpx.Request("POST", url))

    monkeypatch.setattr(subgraph.httpx, "post", post)
    return fake


def meta(age_s=5, number=123):
    return {"block": {"number": number, "timestamp": int(time.time()) - age_s}}


GI = {"gi": "1", "currentState": 9, "ended": False, "globalModelCID": None,
      "startedAtTimestamp": "1", "endedAtTimestamp": None}


def test_gi_state_from_subgraph_names_the_state(graph):
    graph.reply = {"data": {"_meta": meta(),
                            "models": [{"disabled": False, "globalIterations": [GI]}]}}
    out = server.gi_state(model_id=0)
    assert "Model 0, GI 1: state 9 = DINauditorsRegistrationClosed" in out
    assert "source: subgraph, indexed up to block 123" in out
    assert graph.sent[0]["variables"] == {"modelId": "0"}


def test_gi_state_falls_back_when_subgraph_down(graph, monkeypatch):
    graph.reply = httpx.ConnectError("refused")
    monkeypatch.setattr(server.dincli_runner, "run", lambda *a: "GI 1: Started")
    out = server.gi_state(model_id=0, gi=1)
    assert out.startswith("GI 1: Started")
    assert "subgraph skipped: subgraph request failed" in out


def test_gi_state_falls_back_when_gi_not_indexed(graph, monkeypatch):
    graph.reply = {"data": {"_meta": meta(), "models": [{"disabled": False, "globalIterations": []}]}}
    monkeypatch.setattr(server.dincli_runner, "run", lambda *a: "GI 2: Started")
    assert "no GI 2 indexed for model 0" in server.gi_state(model_id=0, gi=2)


def test_graphql_errors_are_unavailable(graph):
    graph.reply = {"errors": [{"message": "bad field"}]}
    with pytest.raises(SubgraphUnavailable, match="bad field"):
        subgraph.query("{ x }")


def test_list_models(graph):
    graph.reply = {"data": {"_meta": meta(), "models": [
        {"modelId": "0", "owner": "0xabc", "isOpenSource": True, "disabled": False,
         "globalIterations": [{"gi": "1", "currentState": 28}]},
        {"modelId": "1", "owner": "0xdef", "isOpenSource": False, "disabled": True,
         "globalIterations": []},
    ]}}
    out = server.list_models(limit=5)
    assert "- model 0 (owner 0xabc, open-source): GI 1 GIended" in out
    assert "- model 1 (owner 0xdef, disabled): no GI yet" in out
    assert "source: subgraph, indexed up to block 123" in out
    assert graph.sent[0]["variables"] == {"first": 5}


def test_list_models_needs_subgraph(monkeypatch):
    monkeypatch.delenv("DIN_SUBGRAPH_URL", raising=False)
    with pytest.raises(Exception, match="needs the subgraph"):
        server.list_models()


def test_bad_network_rejected_before_any_query(graph):
    with pytest.raises(Exception, match="unknown network"):
        server.gi_state(model_id=0, network="mainnet")
    assert graph.sent == []


def test_unknown_state_value():
    assert subgraph.state_name(99) == "unknown(99)"


def test_stale_subgraph_falls_back_to_dincli(graph, monkeypatch):
    """Regression: a rate-limited graph-node reported synced while ~10 h behind (16 Dec 2026)."""
    graph.reply = {"data": {"_meta": meta(age_s=10 * 3600, number=52768817),
                            "models": [{"disabled": False, "globalIterations": [GI]}]}}
    monkeypatch.setattr(server.dincli_runner, "run", lambda *a: "Current global iteration: 2")
    out = server.gi_state(model_id=0)
    assert out.startswith("Current global iteration: 2")
    assert "subgraph is stale: indexed up to block 52768817, 600 min behind" in out


def test_stale_subgraph_fails_list_models(graph):
    graph.reply = {"data": {"_meta": meta(age_s=3600), "models": []}}
    with pytest.raises(Exception, match="stale"):
        server.list_models()


def test_missing_block_time_is_not_trusted():
    with pytest.raises(SubgraphUnavailable, match="block time"):
        subgraph.check_fresh({"_meta": {"block": {"number": 1}}})


PARTICIPANTS_GI = {
    "gi": "1", "currentState": 15,
    "aggregatorRegistrations": [{"validator": "0xagg1"}, {"validator": "0xagg2"}],
    "auditorRegistrations": [{"auditor": "0xaud1"}, {"auditor": "0xaud2"}, {"auditor": "0xaud3"}],
    "auditBatches": [
        {"batchId": "0",
         "scoreCommitments": [{"auditor": "0xaud1", "revealed": True}, {"auditor": "0xaud2", "revealed": False}],
         "scoreSubmissions": [{"auditor": "0xaud1"}, {"auditor": "0xaud1"}]},
        {"batchId": "1", "scoreCommitments": [], "scoreSubmissions": []},
    ],
    "localModelSubmissions": [
        {"modelIndex": "0", "client": "0xc0", "eligible": None, "approved": None, "finalAvgScore": None},
    ],
}


def test_gi_participants_from_subgraph(graph):
    graph.reply = {"data": {"_meta": meta(), "models": [{"globalIterations": [PARTICIPANTS_GI]}]}}
    out = server.gi_participants(model_id=0, gi=1)
    assert "Model 0, GI 1 (state 15 = LMSevaluationStarted)" in out
    assert "Aggregators registered: 2" in out
    assert "Auditors registered: 3" in out
    assert "  - batch 0: 2 auditor(s) committed, 1 revealed, 1 with recorded scores" in out
    assert "  - batch 1: 0 auditor(s) committed, 0 revealed, 0 with recorded scores" in out
    assert "Auditors who committed scores: 2 of 3; revealed: 1; with recorded scores: 1" in out
    assert "  - model 0 from 0xc0: eligible=None" in out
    assert graph.sent[0]["variables"] == {"modelId": "0", "gi": "1"}


def test_gi_participants_falls_back_to_dincli_sections(graph, monkeypatch):
    graph.reply = {"data": {"_meta": meta(age_s=36000), "models": []}}
    calls = []

    def fake_run(command, args, network):
        calls.append((command, args))
        if command == "lms_evaluation":
            raise server.DincliError("boom")
        return f"{command} output"

    monkeypatch.setattr(server.dincli_runner, "run", fake_run)
    out = server.gi_participants(model_id=0, gi=1)
    assert [c for c, _ in calls] == ["gi_aggregators", "gi_auditors", "auditor_batches", "lms_evaluation"]
    assert all(a == ["0", "--gi", "1"] for _, a in calls)
    assert "## Registered auditors\ngi_auditors output" in out
    assert "## Not available\nLocal model submissions and evaluation: boom" in out
    assert "source: dincli (subgraph skipped: subgraph is stale" in out
    assert "commit/reveal progress is unknown (not zero)" in out  # missing data must not read as 0


def test_gi_participants_all_sources_fail(graph, monkeypatch):
    graph.reply = httpx.ConnectError("refused")

    def fail(*a):
        raise server.DincliError("no rpc")

    monkeypatch.setattr(server.dincli_runner, "run", fail)
    with pytest.raises(Exception, match="no rpc"):
        server.gi_participants(model_id=0)


def test_named_network_skips_unlabelled_subgraph(graph, monkeypatch):
    """Regression: network was validated but ignored on the subgraph path (16 Dec 2026)."""
    monkeypatch.delenv("DIN_SUBGRAPH_NETWORK", raising=False)
    monkeypatch.setattr(server.dincli_runner, "run", lambda *a: "GI 1: local")
    out = server.gi_state(model_id=0, network="local")
    assert graph.sent == []
    assert "network 'local' requested" in out


def test_named_network_uses_matching_subgraph(graph, monkeypatch):
    monkeypatch.setenv("DIN_SUBGRAPH_NETWORK", "sepolia_op_devnet")
    graph.reply = {"data": {"_meta": meta(), "models": [{"disabled": False, "globalIterations": [GI]}]}}
    assert "source: subgraph" in server.gi_state(model_id=0, network="sepolia_op_devnet")


MY_ADDRESS = "0x00000000000000000000000000000000000000a1"
OTHER_ADDRESS = "0x00000000000000000000000000000000000000b2"


def test_my_status_reports_roles_batches_and_commit_reveal(graph):
    graph.reply = {"data": {"_meta": meta(), "models": [{
        "owner": MY_ADDRESS,
        "globalIterations": [{
            "gi": "2", "currentState": 20, "ended": False,
            "aggregatorRegistrations": [{"validator": MY_ADDRESS}],
            "auditorRegistrations": [{"auditor": MY_ADDRESS}],
            "localModelSubmissions": [{"modelIndex": "3", "modelCID": "bafy-local",
                                       "eligible": True, "approved": None, "finalAvgScore": None}],
            "auditBatches": [{"batchId": "7", "auditors": [MY_ADDRESS],
                              "scoreCommitments": [{"modelIndex": "0", "revealed": False},
                                                   {"modelIndex": "1", "revealed": True}]}],
            "tier1Batches": [{"batchId": "4", "aggregators": [MY_ADDRESS],
                              "t1Submissions": []}],
            "tier2Batches": [{"aggregators": [MY_ADDRESS],
                              "t2Submissions": [{"aggregator": MY_ADDRESS}]}],
            "t1AggregationCommitments": [{"tier1Batch": {"batchId": "4"}}],
            "t2AggregationCommitments": [{"id": "commit-2"}],
        }],
    }]}}

    out = server.my_status(address=MY_ADDRESS.upper().replace("0X", "0x"), model_id=5, gi=2)

    assert "Roles: model owner, aggregator, auditor, client" in out
    assert "Assigned audit batch(es): 7" in out
    assert "Assigned T1 batch(es): 4; T2 batch(es): 0" in out
    assert "Client submitted: yes (local model index(es): 3)" in out
    assert "batch 7 model 0: committed, not revealed" in out
    assert "batch 7 model 1: revealed" in out
    assert "T1 batch 4: committed, not revealed" in out
    assert "T2 batch 0: committed, revealed" in out
    assert graph.sent[0]["variables"] == {
        "modelId": "5", "gi": "2", "address": MY_ADDRESS.lower()
    }


def test_my_status_old_subgraph_marks_batch_membership_unavailable(graph, monkeypatch):
    requests = []

    def query(gql, variables=None):
        requests.append(gql)
        if "auditors" in gql or "aggregators" in gql:
            raise SubgraphUnavailable('subgraph error: Cannot query field "auditors" on type "AuditBatch"')
        return {
            "_meta": meta(),
            "models": [{
                "owner": OTHER_ADDRESS,
                "globalIterations": [{
                    "gi": "1", "currentState": 15, "ended": False,
                    "aggregatorRegistrations": [],
                    "auditorRegistrations": [{"auditor": MY_ADDRESS}],
                    "localModelSubmissions": [],
                    "auditBatches": [{"batchId": "2", "scoreCommitments": [
                        {"modelIndex": "0", "revealed": False}
                    ]}],
                    "t1AggregationCommitments": [],
                    "t2AggregationCommitments": [],
                }],
            }],
        }

    monkeypatch.setattr(subgraph, "query", query)
    out = subgraph.my_status(MY_ADDRESS, model_id=0, gi=None)

    assert len(requests) == 2
    assert "Roles: auditor" in out
    assert "Assigned batch(es): unavailable" in out
    assert "batch 2 model 0: committed, not revealed" in out


def test_my_status_marks_missing_batch_assignment_as_unknown(graph):
    graph.reply = {"data": {"_meta": meta(), "models": [{
        "owner": OTHER_ADDRESS,
        "globalIterations": [{
            "gi": "1", "currentState": 13, "ended": False,
            "aggregatorRegistrations": [],
            "auditorRegistrations": [{"auditor": MY_ADDRESS}],
            "localModelSubmissions": [],
            "auditBatches": [{"batchId": "0", "auditors": None, "scoreCommitments": []}],
            "tier1Batches": [{"batchId": "0", "aggregators": None, "t1Submissions": []}],
            "tier2Batches": [],
            "t1AggregationCommitments": [],
            "t2AggregationCommitments": [],
        }],
    }]}}

    out = server.my_status(address=MY_ADDRESS, model_id=0)

    assert "Assigned audit batch: unknown" in out
    assert "Assigned aggregation batch: unknown" in out


def test_my_status_rejects_bad_address_before_query(graph):
    with pytest.raises(Exception, match="20-byte"):
        server.my_status(address="0xabc; query", model_id=0)
    assert graph.sent == []
