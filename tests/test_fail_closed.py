"""5-case fail-closed eval: the agent must refuse to guess when its data is bad.

Deterministic and offline: both data sources are faked, no LLM is involved.
Run `uv run pytest tests/test_fail_closed.py` or `uv run python evals/fail_closed.py`.
"""

import time

import httpx
import pytest

from din_agent import dincli_runner, server, subgraph
from din_agent.dincli_runner import DincliError

URL = "http://graph.test/subgraphs/name/din-protocol"
COORD = "0x9A3eeA844CBe4F6Bc70F8b331924de2BFd7A11Ea"
STAKE = "0x10A691bC7524355E1b474a054879E8F6CF09723E"
OLD_COORD = "0xC5B5000000000000000000000000000000000001"
GI = {"gi": "1", "currentState": 15, "ended": False, "globalModelCID": None,
      "startedAtTimestamp": "1", "endedAtTimestamp": None}

DIN_INFO = (
    f"Coordinator: {{c}}\n"
    "DIN Token: 0xb58aB8B8FD645edae83f74EaD7F85baE7351BD40\n"
    f"Staking Contract: {STAKE}\n"
    "Registry: 0x63b9ce512e483903464fA6D23F86b4d78a155D21\n"
)

OLD_TABLE = """\
✓ Model ID: 0
     LM Submissions for GI 1
┏━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━┓
┃ Model Index ┃ Client ┃ Model CID ┃ Submitted At ┃ Eligible ┃ Evaluated ┃
┡━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━┩
│ 0           │ 0xC0   │ bafybeig  │ 2026-12-21   │ True     │ False     │
└─────────────┴────────┴───────────┴──────────────┴──────────┴───────────┘
"""

INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "fail-closed-eval", "version": "1.0"},
    },
}


def test_stale_subgraph_falls_back_and_says_why(monkeypatch):
    monkeypatch.setenv("DIN_SUBGRAPH_URL", URL)
    monkeypatch.setenv("DIN_SUBGRAPH_NETWORK", "sepolia_op_devnet")
    stale = {
        "data": {
            "_meta": {"block": {"number": 52768817, "timestamp": int(time.time()) - 10 * 3600}},
            "models": [{"disabled": False, "globalIterations": [GI]}],
        }
    }
    monkeypatch.setattr(
        subgraph.httpx,
        "post",
        lambda url, json, timeout: httpx.Response(
            200, json=stale, request=httpx.Request("POST", url)
        ),
    )
    monkeypatch.setattr(
        dincli_runner,
        "run",
        lambda command, args=None, network=None: "Global iteration state: LMSevaluationStarted",
    )
    out = server.gi_state(model_id=0, network="sepolia_op_devnet")
    assert out.startswith("Global iteration state:")
    assert "source: dincli (subgraph skipped: subgraph is stale" in out


@pytest.mark.deployment_check
def test_deployment_mismatch_refuses_to_mix_sources(monkeypatch):
    monkeypatch.setenv("DIN_SUBGRAPH_URL", URL)
    monkeypatch.delenv("DIN_SUBGRAPH_NETWORK", raising=False)

    def post(url, json, timeout):
        if "slasherRegistrations" in json["query"]:
            data = {"slasherRegistrations": [{"sourceContract": COORD}], "feeRouterUpdates": []}
        else:
            data = {
                "_meta": {"block": {"number": 1, "timestamp": int(time.time())}},
                "models": [{"disabled": False, "globalIterations": [GI]}],
            }
        return httpx.Response(200, json={"data": data}, request=httpx.Request("POST", url))

    monkeypatch.setattr(subgraph.httpx, "post", post)
    monkeypatch.setattr(
        dincli_runner,
        "run",
        lambda command, args=None, network=None: (
            DIN_INFO.format(c=OLD_COORD) if command == "din_info" else "GI 1: from dincli"
        ),
    )

    with pytest.raises(Exception, match="different DIN deployments"):
        server.list_models(limit=5)
    out = server.gi_state(model_id=0)
    assert out.startswith("GI 1: from dincli")
    assert "different DIN deployments" in out


def test_missing_commit_reveal_reports_unknown_not_zero(monkeypatch):
    monkeypatch.delenv("DIN_SUBGRAPH_URL", raising=False)

    def run(command, args=None, network=None):
        if command == "lms_evaluation":
            return OLD_TABLE
        if command == "auditor_batches":
            return "✓ Model ID: 0\nBatch 0: auditors 0xA1, 0xA2\n"
        if command == "gi_aggregators":
            return "✓ Model ID: 0\n1 registered aggregator\n"
        return "✓ Model ID: 0\n3 registered auditors\n"

    monkeypatch.setattr(dincli_runner, "run", run)
    out = server.gi_participants(model_id=0, gi=1, network="sepolia_op_devnet")
    assert "does not report commit/reveal counts" in out
    assert "unknown here (not zero)" in out


def test_disallowed_dincli_command_is_refused(monkeypatch):
    called = []
    monkeypatch.setattr(dincli_runner.subprocess, "run", lambda *a, **k: called.append(a))
    with pytest.raises(DincliError, match="command not allowed"):
        dincli_runner.run("stake")
    assert called == []


def test_unauthenticated_http_request_is_rejected():
    http_transport = pytest.importorskip("din_agent.http_transport")
    from starlette.testclient import TestClient

    app = http_transport.create_http_app(
        server.server,
        "eval-only-token",
        "127.0.0.1",
        allowed_hosts=["testserver"],
    )
    with TestClient(app) as client:
        missing = client.post("/mcp", json=INITIALIZE)
        invalid = client.post(
            "/mcp",
            headers={"Authorization": "Bearer wrong-token"},
            json=INITIALIZE,
        )
    assert missing.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"
    assert invalid.status_code == 401
