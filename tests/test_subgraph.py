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
    assert "source: subgraph (local), indexed up to block 123" in out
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
    assert "source: subgraph (local), indexed up to block 123" in out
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
    assert "  - batch 0: 2 auditor(s) committed, 1 revealed, 1 with recorded scores (1/2 score(s) revealed, 2 recorded)" in out
    assert "  - batch 1: 0 auditor(s) committed, 0 revealed, 0 with recorded scores (0/0 score(s) revealed, 0 recorded)" in out
    assert "Auditors who committed scores: 2 of 3; revealed: 1; with recorded scores: 1" in out
    assert "Individual scores (one per auditor per model): 1 of 2 committed score(s) revealed; 2 recorded" in out
    assert "  - model 0 from 0xc0: eligible=None" in out
    assert graph.sent[0]["variables"] == {"modelId": "0", "gi": "1"}


def test_gi_participants_reports_partial_and_multi_model_scores(graph):
    gi = {
        "gi": "1", "currentState": 16,
        "aggregatorRegistrations": [],
        "auditorRegistrations": [{"auditor": "0xaud1"}, {"auditor": "0xaud2"}],
        "auditBatches": [
            {"batchId": "0",
             "scoreCommitments": [
                 {"auditor": "0xaud1", "revealed": True},
                 {"auditor": "0xaud1", "revealed": True},
                 {"auditor": "0xaud2", "revealed": True},
                 {"auditor": "0xaud2", "revealed": False},
             ],
             "scoreSubmissions": [
                 {"auditor": "0xaud1"},
                 {"auditor": "0xaud1"},
                 {"auditor": "0xaud2"},
             ]},
        ],
        "localModelSubmissions": [],
    }
    graph.reply = {"data": {"_meta": meta(), "models": [{"globalIterations": [gi]}]}}
    out = server.gi_participants(model_id=0, gi=1)
    assert "  - batch 0: 2 auditor(s) committed, 2 revealed (1 partial), 2 with recorded scores (3/4 score(s) revealed, 3 recorded)" in out
    assert "Auditors who committed scores: 2 of 2; revealed: 2 (1 partial); with recorded scores: 2" in out
    assert "Individual scores (one per auditor per model): 3 of 4 committed score(s) revealed; 3 recorded" in out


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


def test_default_subgraph_target_is_local(monkeypatch):
    monkeypatch.delenv("DIN_SUBGRAPH_TARGET", raising=False)
    monkeypatch.setenv("DIN_SUBGRAPH_URL", URL)
    monkeypatch.setenv("DIN_SUBGRAPH_LIVE_URL", "https://live.test/query")
    assert subgraph.target() == "local"
    assert subgraph.url_env_name() == "DIN_SUBGRAPH_URL"
    assert subgraph.url() == URL


def test_live_target_uses_live_url_and_labels_source(monkeypatch):
    live_url = "https://live.test/subgraphs/din-devnet"
    monkeypatch.setenv("DIN_SUBGRAPH_TARGET", " LIVE ")
    monkeypatch.setenv("DIN_SUBGRAPH_URL", URL)
    monkeypatch.setenv("DIN_SUBGRAPH_LIVE_URL", live_url)
    seen = []

    def post(url, json, timeout):
        seen.append(url)
        reply = {"data": {"_meta": meta(), "models": [{"disabled": False, "globalIterations": [GI]}]}}
        return httpx.Response(200, json=reply, request=httpx.Request("POST", url))

    monkeypatch.setattr(subgraph.httpx, "post", post)
    out = server.gi_state(model_id=0)
    assert seen == [live_url]
    assert "source: subgraph (live), indexed up to block 123" in out


def test_live_target_without_live_url_does_not_fall_back_to_local(monkeypatch):
    monkeypatch.setenv("DIN_SUBGRAPH_TARGET", "live")
    monkeypatch.setenv("DIN_SUBGRAPH_URL", URL)
    monkeypatch.delenv("DIN_SUBGRAPH_LIVE_URL", raising=False)
    monkeypatch.setattr(server.dincli_runner, "run", lambda *a: "GI 1: from dincli")
    out = server.gi_state(model_id=0)
    assert out.startswith("GI 1: from dincli")
    assert "DIN_SUBGRAPH_LIVE_URL is not set" in out


def test_unknown_subgraph_target_fails_closed(monkeypatch):
    monkeypatch.setenv("DIN_SUBGRAPH_TARGET", "staging")
    monkeypatch.setenv("DIN_SUBGRAPH_URL", URL)
    monkeypatch.setattr(server.dincli_runner, "run", lambda *a: "GI 1: from dincli")
    out = server.gi_state(model_id=0)
    assert out.startswith("GI 1: from dincli")
    assert "unknown DIN_SUBGRAPH_TARGET 'staging'" in out
    with pytest.raises(Exception, match="unknown DIN_SUBGRAPH_TARGET 'staging'"):
        server.list_models()


MODEL_INFO = {
    "modelId": "0",
    "owner": "0xbe77e7fbdb328e59c945c7b8121d917d731dbccd",
    "isOpenSource": True,
    "disabled": False,
    "manifestCID": "0x9464760b32cfc1a30085e104726231f90d70eac58ad7e85c233698e923a2eac5",
    "taskCoordinator": "0x113553e1a2b93246302fabbe061b6fa610c95039",
    "taskAuditor": "0x04760cd3f8bf7311404eaa7c0c198b605b4a0c74",
    "createdAtBlock": "52433113",
    "createdAtTimestamp": "1796668766",
    "globalIterations": [{"gi": "1", "currentState": 16, "ended": False}],
}


def test_model_info_from_subgraph(graph):
    graph.reply = {"data": {"_meta": meta(), "models": [MODEL_INFO]}}
    out = server.model_info(model_id=0)
    assert "Model 0 (open-source, enabled)" in out
    assert "owner: 0xbe77e7fbdb328e59c945c7b8121d917d731dbccd" in out
    assert "task coordinator: 0x113553e1a2b93246302fabbe061b6fa610c95039" in out
    assert "task auditor: 0x04760cd3f8bf7311404eaa7c0c198b605b4a0c74" in out
    assert "manifest CID (bytes32 digest): 0x9464760b" in out
    assert "genesis model CID: not indexed by the subgraph" in out
    assert "latest GI: GI 1 (state 16 = LMSevaluationRevealStarted, ended: no)" in out
    assert "source: subgraph (local), indexed up to block 123" in out
    assert graph.sent[0]["variables"] == {"modelId": "0"}


def test_model_info_private_disabled_without_gi(graph):
    model = MODEL_INFO | {"modelId": "2", "isOpenSource": False, "disabled": True,
                          "globalIterations": []}
    graph.reply = {"data": {"_meta": meta(), "models": [model]}}
    out = server.model_info(model_id=2)
    assert "Model 2 (private, disabled)" in out
    assert "latest GI: none yet" in out


def test_model_info_falls_back_when_not_indexed(graph, monkeypatch):
    graph.reply = {"data": {"_meta": meta(), "models": []}}
    monkeypatch.setattr(server.dincli_runner, "run",
                        lambda *a: "Task Auditor Address : 0x0476")
    out = server.model_info(model_id=7)
    assert out.startswith("Task Auditor Address : 0x0476")
    assert "subgraph skipped: model 7 not found in the subgraph" in out


def test_model_info_bad_network_rejected_before_any_query(graph):
    with pytest.raises(Exception, match="unknown network"):
        server.model_info(model_id=0, network="mainnet")
    assert graph.sent == []


def test_model_info_all_sources_fail(graph, monkeypatch):
    graph.reply = httpx.ConnectError("refused")

    def fail(*a):
        raise server.DincliError("no rpc")

    monkeypatch.setattr(server.dincli_runner, "run", fail)
    with pytest.raises(Exception, match="no rpc"):
        server.model_info(model_id=0)
