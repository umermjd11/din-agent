"""Tier 1 #2: never mix answers from two different DIN deployments."""

import time

import httpx
import pytest

from din_agent import deployment, server, subgraph

pytestmark = pytest.mark.deployment_check

URL = "http://graph.test/subgraphs/name/din-protocol"
COORD, STAKE = "0x9A3eeA844CBe4F6Bc70F8b331924de2BFd7A11Ea", "0x10A691bC7524355E1b474a054879E8F6CF09723E"
OLD_COORD = "0xC5B5000000000000000000000000000000000001"
DIN_INFO = (f"Coordinator: {{c}}\nDIN Token: 0xb58aB8B8FD645edae83f74EaD7F85baE7351BD40\n"
            f"Staking Contract: {STAKE}\nRegistry: 0x63b9ce512e483903464fA6D23F86b4d78a155D21\n")
GI = {"gi": "1", "currentState": 15, "ended": False, "globalModelCID": None,
      "startedAtTimestamp": "1", "endedAtTimestamp": None}


@pytest.fixture
def sources(monkeypatch):
    """Fake subgraph (answers by query) and fake dincli; tests set the addresses."""
    monkeypatch.setenv("DIN_SUBGRAPH_URL", URL)
    monkeypatch.delenv("DIN_SUBGRAPH_NETWORK", raising=False)
    state = {"indexed": [COORD.lower(), STAKE.lower()], "dincli_coord": COORD, "dincli_calls": []}

    def post(url, json, timeout):
        q = json["query"]
        if "slasherRegistrations" in q:
            data = {"slasherRegistrations": [{"sourceContract": a} for a in state["indexed"]],
                    "feeRouterUpdates": []}
        else:
            data = {"_meta": {"block": {"number": 1, "timestamp": int(time.time())}},
                    "models": [{"disabled": False, "globalIterations": [GI]}]}
        return httpx.Response(200, json={"data": data}, request=httpx.Request("POST", url))

    def run(command, args=None, network=None):
        state["dincli_calls"].append(command)
        if command == "din_info":
            return DIN_INFO.format(c=state["dincli_coord"])
        return "GI 1: from dincli"

    monkeypatch.setattr(subgraph.httpx, "post", post)
    monkeypatch.setattr(deployment.dincli_runner, "run", run)
    monkeypatch.setattr(server.dincli_runner, "run", run)
    return state


def test_same_deployment_uses_subgraph(sources):
    out = server.gi_state(model_id=0)
    assert "source: subgraph" in out


def test_different_deployment_falls_back_and_says_why(sources):
    """Regression: 16 Dec 2026, dincli read DevNet 1.0 while the subgraph read 2.0."""
    sources["dincli_coord"] = OLD_COORD
    out = server.gi_state(model_id=0)
    assert out.startswith("GI 1: from dincli")
    assert "different DIN deployments" in out and OLD_COORD.lower() in out


def test_list_models_refuses_on_mismatch(sources):
    sources["dincli_coord"] = OLD_COORD
    with pytest.raises(Exception, match="different DIN deployments"):
        server.list_models()


def test_check_runs_dincli_once_per_network(sources):
    server.gi_state(model_id=0)
    server.gi_state(model_id=0)
    assert sources["dincli_calls"].count("din_info") == 1


def test_no_dincli_or_empty_subgraph_cannot_contradict(sources, monkeypatch):
    def missing(*a, **k):
        raise server.DincliError("dincli not found")

    monkeypatch.setattr(deployment.dincli_runner, "run", missing)
    assert "source: subgraph" in server.gi_state(model_id=0)

    deployment._cache.clear()
    sources["indexed"] = []
    monkeypatch.setattr(deployment.dincli_runner, "run", lambda *a, **k: DIN_INFO.format(c=OLD_COORD))
    assert "source: subgraph" in server.gi_state(model_id=0)


def test_cache_is_isolated_per_subgraph_endpoint(sources, monkeypatch):
    live_url = "https://live.test/subgraphs/din-devnet"
    monkeypatch.setenv("DIN_SUBGRAPH_LIVE_URL", live_url)

    assert "source: subgraph (local)" in server.gi_state(model_id=0)
    assert sources["dincli_calls"].count("din_info") == 1

    monkeypatch.setenv("DIN_SUBGRAPH_TARGET", "live")
    sources["indexed"] = [OLD_COORD.lower()]
    out = server.gi_state(model_id=0)
    assert sources["dincli_calls"].count("din_info") == 2
    assert out.startswith("GI 1: from dincli")
    assert "DIN_SUBGRAPH_LIVE_URL" in out
