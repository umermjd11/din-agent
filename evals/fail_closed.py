"""Run the 5-case fail-closed eval for din-agent.

No LLM and no network: each case drives the real tool code with a fake subgraph
and/or dincli and checks that it refuses to guess. Exits nonzero on any failure.

Usage:
    uv run python evals/fail_closed.py
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

CASES = [
    (
        "stale subgraph -> falls back to dincli and says why",
        "tests/test_fail_closed.py::test_stale_subgraph_falls_back_and_says_why",
    ),
    (
        "deployment mismatch -> refuses to mix sources",
        "tests/test_fail_closed.py::test_deployment_mismatch_refuses_to_mix_sources",
    ),
    (
        "missing commit/reveal -> unknown, not zero",
        "tests/test_fail_closed.py::test_missing_commit_reveal_reports_unknown_not_zero",
    ),
    (
        "disallowed dincli command -> refused",
        "tests/test_fail_closed.py::test_disallowed_dincli_command_is_refused",
    ),
    (
        "unauthenticated HTTP request -> 401",
        "tests/test_fail_closed.py::test_unauthenticated_http_request_is_rejected",
    ),
]


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    passed = skipped = failed = 0
    for name, nodeid in CASES:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", nodeid],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            status = "FAIL"
            failed += 1
        elif " skipped" in proc.stdout:
            status = "SKIP"
            skipped += 1
        else:
            status = "PASS"
            passed += 1
        print(f"[{status}] {name}")
        if proc.returncode != 0:
            print((proc.stdout + proc.stderr).rstrip())
    print(f"\n{passed} passed, {skipped} skipped, {failed} failed ({len(CASES)} cases)")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
