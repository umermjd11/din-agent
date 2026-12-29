import subprocess

import pytest

from din_agent import dincli_runner, server
from din_agent.dincli_runner import DincliError


class FakeProc:
    def __init__(self, stdout="", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, "", returncode


@pytest.fixture
def calls(monkeypatch):
    """Replace subprocess.run so tests never touch the chain; record each argv."""
    seen = []

    def fake_run(argv, **kw):
        assert kw["stdin"] is subprocess.DEVNULL  # never let dincli read the MCP stream
        assert kw["env"]["COLUMNS"] == "250"  # wide tables: no wrapped addresses
        seen.append(argv)
        return FakeProc("Active Network: sepolia_op_devnet\n\x1b[1mGI 3: Training\x1b[0m\n")

    monkeypatch.setattr(dincli_runner.shutil, "which", lambda _: "/bin/dincli")
    monkeypatch.setattr(dincli_runner.subprocess, "run", fake_run)
    return seen


def test_gi_state_falls_back_to_dincli_without_subgraph(calls, monkeypatch):
    monkeypatch.delenv("DIN_SUBGRAPH_URL", raising=False)
    out = server.gi_state(model_id=0, gi=3, network="sepolia_op_devnet")
    assert out.startswith("GI 3: Training")
    assert "source: dincli (subgraph skipped: DIN_SUBGRAPH_URL is not set)" in out
    assert calls[0] == ["/bin/dincli", "--network", "sepolia_op_devnet",
                        "task", "gi", "show-state", "0", "--gi", "3"]


def test_unknown_network_rejected(calls):
    with pytest.raises(Exception, match="unknown network"):
        server.din_contracts(network="mainnet; rm -rf /")
    assert calls == []


def test_negative_ids_rejected(calls):
    with pytest.raises(Exception, match="non-negative"):
        server.gi_state(model_id=-1)


def test_only_allowed_commands_run():
    with pytest.raises(DincliError, match="not allowed"):
        dincli_runner.run("stake")


def test_failure_and_timeout_become_errors(monkeypatch):
    monkeypatch.setattr(dincli_runner.shutil, "which", lambda _: "/bin/dincli")
    monkeypatch.setattr(dincli_runner.subprocess, "run", lambda *a, **k: FakeProc("boom", 1))
    with pytest.raises(DincliError, match="exit 1"):
        dincli_runner.run("version")

    def slow(*a, **k):
        raise subprocess.TimeoutExpired("dincli", 60)

    monkeypatch.setattr(dincli_runner.subprocess, "run", slow)
    with pytest.raises(DincliError, match="timed out"):
        dincli_runner.run("version")


def test_password_prompt_is_reported_not_answered(monkeypatch):
    monkeypatch.setattr(dincli_runner.shutil, "which", lambda _: "/bin/dincli")
    monkeypatch.setattr(dincli_runner.subprocess, "run",
                        lambda *a, **k: FakeProc("Error loading account:\nEnter wallet password:", 1))
    with pytest.raises(DincliError, match="never handles wallet secrets"):
        dincli_runner.run("din_info")


def test_dincli_path_and_cwd_from_env(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setenv("DIN_DINCLI", "/opt/dincli-pr")
    monkeypatch.setenv("DIN_DINCLI_CWD", str(tmp_path))
    monkeypatch.setattr(dincli_runner.shutil, "which", lambda name: name)

    def fake_run(argv, **kw):
        seen["argv"], seen["cwd"] = argv, kw["cwd"]
        return FakeProc("ok")

    monkeypatch.setattr(dincli_runner.subprocess, "run", fake_run)
    dincli_runner.run("version")
    assert seen == {"argv": ["/opt/dincli-pr", "version"], "cwd": str(tmp_path)}


def test_clean_strips_banner_and_footer():
    raw = ("Active Network: sepolia_op_devnet\n✓ Active Web3: https://rpc/****\n✓ Model ID: 0\n"
           "9 Registered Auditors:\n✓ Registered auditors shown!\n")
    assert dincli_runner.clean(raw) == "✓ Model ID: 0\n9 Registered Auditors:"


def test_traceback_is_trimmed_to_cause(monkeypatch):
    monkeypatch.setattr(dincli_runner.shutil, "which", lambda _: "/bin/dincli")
    crash = ("WARNING LOCAL_RPC_URL not found in .env\nTraceback (most recent call last):\n"
             '  File "main.py", line 1\n    app()\nValueError: no RPC URL\n')
    monkeypatch.setattr(dincli_runner.subprocess, "run", lambda *a, **k: FakeProc(crash, 1))
    with pytest.raises(DincliError) as e:
        dincli_runner.run("version")
    assert str(e.value).endswith("WARNING LOCAL_RPC_URL not found in .env\nValueError: no RPC URL")
    assert "main.py" not in str(e.value)


LM_TABLE = """\
✓ Model ID: 0
     LM Submissions for GI 1
┏━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━┓
┃ Model Index ┃ Client ┃ Model CID ┃ Submitted At ┃ Eligible ┃ Evaluated ┃ Committed ┃ Revealed ┃ Approved ┃
┡━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━┩
│ 0           │ 0xC0   │ bafybeig  │ 2026-12-21   │ True     │ False     │ 2/3       │ 1/3      │ False    │
│ 1           │ 0xC1   │ bafybeih  │ 2026-12-21   │ True     │ False     │ —         │ —        │ False    │
└─────────────┴────────┴───────────┴──────────────┴──────────┴───────────┴───────────┴──────────┴──────────┘
"""

OLD_TABLE = """\
✓ Model ID: 0
     LM Submissions for GI 1
┏━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━┓
┃ Model Index ┃ Client ┃ Model CID ┃ Submitted At ┃ Eligible ┃ Evaluated ┃
┡━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━┩
│ 0           │ 0xC0   │ bafybeig  │ 2026-12-21   │ True     │ False     │
└─────────────┴────────┴───────────┴──────────────┴──────────┴───────────┘
"""


def _fake_dincli(monkeypatch, lms_output):
    """Fake every dincli read used by gi_participants; lms-evaluation returns the table."""
    def fake_run(argv, **kw):
        joined = " ".join(argv)
        if "lms-evaluation show" in joined:
            return FakeProc(lms_output)
        if "auditor-batches" in joined:
            return FakeProc("✓ Model ID: 0\nBatch 0: auditors 0xA1, 0xA2\n")
        if "show-registered-aggregators" in joined:
            return FakeProc("✓ Model ID: 0\n1 registered aggregator\n")
        return FakeProc("✓ Model ID: 0\n3 registered auditors\n")

    monkeypatch.setenv("DIN_SUBGRAPH_URL", "")
    monkeypatch.delenv("DIN_SUBGRAPH_URL", raising=False)
    monkeypatch.setattr(dincli_runner.shutil, "which", lambda _: "/bin/dincli")
    monkeypatch.setattr(dincli_runner.subprocess, "run", fake_run)


def test_gi_participants_reports_dincli_commit_reveal_counts(monkeypatch):
    _fake_dincli(monkeypatch, LM_TABLE)
    out = server.gi_participants(model_id=0, gi=1, network="sepolia_op_devnet")
    assert "## Commit/reveal progress" in out
    assert "model 0: 2/3 committed, 1/3 revealed" in out
    assert "model 1: — committed, — revealed" in out
    assert "does not mean no auditor has acted" in out
    assert "unknown" not in out


def test_gi_participants_says_unknown_on_old_dincli(monkeypatch):
    _fake_dincli(monkeypatch, OLD_TABLE)
    out = server.gi_participants(model_id=0, gi=1, network="sepolia_op_devnet")
    assert "does not report commit/reveal counts" in out
    assert "unknown here (not zero)" in out


def test_model_info_falls_back_to_dincli_without_subgraph(calls, monkeypatch):
    monkeypatch.delenv("DIN_SUBGRAPH_URL", raising=False)
    out = server.model_info(model_id=0, network="sepolia_op_devnet")
    assert "source: dincli (subgraph skipped: DIN_SUBGRAPH_URL is not set)" in out
    assert calls[0] == ["/bin/dincli", "--network", "sepolia_op_devnet", "task", "explore", "0"]


def test_model_info_negative_id_rejected(calls):
    with pytest.raises(Exception, match="non-negative"):
        server.model_info(model_id=-1)
    assert calls == []
