import pytest
from starlette.testclient import TestClient

from din_agent.http_transport import create_http_app
from din_agent.server import server

INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "http-test", "version": "1.0"},
    },
}


def test_streamable_http_requires_and_accepts_bearer_token():
    app = create_http_app(
        server,
        "test-only-token",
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
        valid = client.post(
            "/mcp",
            headers={
                "Authorization": "Bearer test-only-token",
                "Accept": "application/json, text/event-stream",
            },
            json=INITIALIZE,
        )

    assert missing.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"
    assert invalid.status_code == 401
    assert valid.status_code == 200
    assert valid.json()["result"]["serverInfo"]["name"] == "din-agent"


@pytest.mark.parametrize("token", ["", "  ", "token with spaces"])
def test_http_transport_rejects_empty_or_whitespace_tokens(token):
    with pytest.raises(ValueError, match="must be set"):
        create_http_app(server, token, "127.0.0.1")


def test_non_loopback_http_requires_host_allowlist():
    with pytest.raises(ValueError, match="required for non-loopback"):
        create_http_app(server, "test-only-token", "0.0.0.0")


def test_http_origins_require_host_allowlist():
    with pytest.raises(ValueError, match="required when origins"):
        create_http_app(
            server,
            "test-only-token",
            "127.0.0.1",
            allowed_origins=["https://mcp.example.com"],
        )
