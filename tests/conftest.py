import pytest

from din_agent import deployment


def pytest_configure(config):
    config.addinivalue_line("markers", "deployment_check: run the real subgraph/dincli deployment check")


@pytest.fixture(autouse=True)
def _deployment_check(request, monkeypatch):
    """Most tests fake one source at a time, so the deployment check (which needs both)
    is off unless a test asks for it with @pytest.mark.deployment_check."""
    monkeypatch.setattr(deployment, "_cache", {})
    if request.node.get_closest_marker("deployment_check") is None:
        monkeypatch.setattr(deployment, "check", lambda network: None)
