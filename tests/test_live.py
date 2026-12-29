"""Opt-in live smoke tests against a real DIN deployment.

Excluded from the default pytest run (`pyproject.toml` sets `-m 'not live'`).
Run them with:

    DIN_SUBGRAPH_URL=... DIN_SUBGRAPH_NETWORK=... DIN_DINCLI=... \\
    # or live:
    DIN_SUBGRAPH_TARGET=live DIN_SUBGRAPH_LIVE_URL=... DIN_SUBGRAPH_NETWORK=... \\
        uv run pytest -m live

Needs DIN_SUBGRAPH_URL and/or DIN_DINCLI. Optional: DIN_LIVE_MODEL_ID (default 0),
DIN_LIVE_GI (default: the model's latest round), DIN_LIVE_NETWORK (default
DIN_SUBGRAPH_NETWORK).
"""

import os
import re
import shutil

import pytest

from din_agent import server, subgraph

pytestmark = pytest.mark.live


def _env(name: str) -> str | None:
    return os.environ.get(name, "").strip() or None


def _subgraph_url() -> str | None:
    try:
        return subgraph.url()
    except subgraph.SubgraphUnavailable:
        return None


@pytest.fixture(autouse=True)
def _requires_live_env():
    if _subgraph_url() is None and _env("DIN_DINCLI") is None:
        pytest.skip("live tests need DIN_SUBGRAPH_URL / DIN_SUBGRAPH_LIVE_URL and/or DIN_DINCLI")


def _network() -> str | None:
    return _env("DIN_LIVE_NETWORK") or _env("DIN_SUBGRAPH_NETWORK")


def _target() -> tuple[int, int | None, str | None]:
    model_id = int(_env("DIN_LIVE_MODEL_ID") or "0")
    gi_raw = _env("DIN_LIVE_GI")
    return model_id, int(gi_raw) if gi_raw is not None else None, _network()


def _require_dincli() -> None:
    exe = _env("DIN_DINCLI") or "dincli"
    if shutil.which(exe) is None:
        pytest.skip(f"live test needs a dincli executable ({exe!r} not found)")


def test_live_dincli_version():
    _require_dincli()
    out = server.dincli_version()
    assert out.strip()
    assert "Traceback" not in out


def test_live_din_contracts():
    _require_dincli()
    out = server.din_contracts(network=_network())
    assert re.search(r"Coordinator:\s*0x[0-9a-fA-F]{40}", out), out
    assert re.search(r"Staking Contract:\s*0x[0-9a-fA-F]{40}", out), out


def test_live_gi_state():
    model_id, gi, network = _target()
    out = server.gi_state(model_id=model_id, gi=gi, network=network)
    assert out.strip()
    assert "Traceback" not in out
    if "source: subgraph" in out:
        assert re.search(rf"Model {model_id}, GI \d+: state \d+ = \w+", out), out
        assert "ended:" in out
    else:
        assert "source: dincli (subgraph skipped:" in out, out
        assert "Global iteration state:" in out, out


def test_live_gi_participants():
    model_id, gi, network = _target()
    out = server.gi_participants(model_id=model_id, gi=gi, network=network)
    assert out.strip()
    assert "Traceback" not in out
    assert "## Commit/reveal progress" in out, out
    if "source: subgraph" in out:
        assert "Aggregators registered:" in out
        assert "Auditors registered:" in out
        assert "Auditors who committed scores:" in out
    else:
        assert "source: dincli (subgraph skipped:" in out, out
        assert "## Registered aggregators" in out
        assert "## Auditor batches" in out


def test_live_list_models():
    if _subgraph_url() is None:
        pytest.skip("list_models needs a configured subgraph URL for the active target")
    try:
        out = server.list_models(limit=5)
    except Exception as e:
        if "stale" in str(e) or "request failed" in str(e):
            pytest.skip(f"subgraph not usable for a live check: {e}")
        raise
    assert out.strip()
    assert re.search(r"source: subgraph \((?:local|live)\), indexed up to block \d+", out), out
    assert "model " in out or "No models registered" in out


def test_live_model_info():
    model_id, _gi, network = _target()
    out = server.model_info(model_id=model_id, network=network)
    assert out.strip()
    assert "Traceback" not in out
    if "source: subgraph" in out:
        assert re.search(rf"Model {model_id} \(", out), out
        assert re.search(r"task coordinator:\s*0x[0-9a-fA-F]{40}", out), out
        assert re.search(r"task auditor:\s*0x[0-9a-fA-F]{40}", out), out
    else:
        assert "source: dincli (subgraph skipped:" in out, out
        assert re.search(r"Task Coordinator Address\s*:\s*0x[0-9a-fA-F]{40}", out), out
        assert re.search(r"Task Auditor Address\s*:\s*0x[0-9a-fA-F]{40}", out), out
