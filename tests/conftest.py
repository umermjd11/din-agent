import pytest

from din_agent import deployment


@pytest.fixture(autouse=True)
def _deployment_check(request, monkeypatch):
    """Most tests fake one source at a time, so the deployment check (which needs both)
    is off unless a test asks for it with @pytest.mark.deployment_check."""
    monkeypatch.setattr(deployment, "_cache", {})
    if request.node.get_closest_marker("live") is not None:
        return  # live tests use the real env, RPC URL and deployment check
    # No real RPC in unit tests: the chain-head check is off unless a test sets it up.
    monkeypatch.delenv("DIN_RPC_URL", raising=False)
    monkeypatch.delenv("DIN_DINCLI_CWD", raising=False)
    monkeypatch.delenv("DIN_SUBGRAPH_TARGET", raising=False)
    monkeypatch.delenv("DIN_SUBGRAPH_LIVE_URL", raising=False)
    if request.node.get_closest_marker("deployment_check") is None:
        monkeypatch.setattr(deployment, "check", lambda network: None)
