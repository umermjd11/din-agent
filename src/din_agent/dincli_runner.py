"""Run read-only dincli commands safely and return clean text.

Only the commands in ALLOWED can run. Arguments are passed as a list (no shell),
so user input can never become an extra command or flag.
"""

import os
import re
import shutil
import subprocess

# Every command this module may run: name -> fixed dincli argument prefix.
ALLOWED: dict[str, list[str]] = {
    "version": ["version"],
    "din_info": ["system", "din-info"],
    "gi_state": ["task", "gi", "show-state"],
    "model_info": ["task", "explore"],
    "gi_auditors": ["model-owner", "gi", "show-registered-auditors"],
    "gi_aggregators": ["model-owner", "gi", "show-registered-aggregators"],
    "auditor_batches": ["model-owner", "auditor-batches", "show"],
    "lms_evaluation": ["model-owner", "lms-evaluation", "show"],
}

TIMEOUT_S = 60
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


class DincliError(RuntimeError):
    """dincli is missing, timed out, or exited with an error."""


def run(command: str, args: list[str] | None = None, network: str | None = None) -> str:
    if command not in ALLOWED:
        raise DincliError(f"command not allowed: {command}")
    # DIN_DINCLI: which dincli to run (default: the one on PATH).
    # DIN_DINCLI_CWD: folder to run it in. dincli reads RPC URLs from ./.env, so this
    # should be the folder holding your .env (e.g. a test-run state dir).
    exe = shutil.which(os.environ.get("DIN_DINCLI", "dincli"))
    if exe is None:
        raise DincliError("dincli not found (set DIN_DINCLI or put dincli on PATH)")
    cwd = os.environ.get("DIN_DINCLI_CWD") or None
    # dincli draws rich tables sized to the terminal; with no terminal they wrap at 80
    # columns and split addresses and CIDs across lines. Give it room.
    env = os.environ | {"COLUMNS": "250"}

    argv = [exe]
    if network:
        argv += ["--network", network]
    argv += ALLOWED[command] + (args or [])

    try:
        # stdin=DEVNULL: an MCP stdio server's stdin carries the client's JSON-RPC
        # messages. dincli must never read them (e.g. as a wallet password prompt).
        proc = subprocess.run(
            argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT_S,
            cwd=cwd, env=env, check=False,
        )
    except subprocess.TimeoutExpired as e:
        raise DincliError(f"dincli {command} timed out after {TIMEOUT_S}s") from e

    out = clean(proc.stdout + proc.stderr)
    if "Enter wallet password" in out:
        raise DincliError(
            f"dincli {command} needs a wallet password, and din-agent never handles wallet "
            "secrets. This command loads the wallet even though it only reads data."
        )
    if proc.returncode != 0:
        raise DincliError(f"dincli {command} failed (exit {proc.returncode}):\n{short_error(out)}")
    return out


# Lines dincli prints around every command that carry no data for the reader:
# the network banner, the (masked) RPC URL, and the "✓ ... shown!" footer.
_NOISE = re.compile(r"^(Active Network:|✓ Active Web3:|✓ .* shown!$)")


def short_error(out: str) -> str:
    """dincli crashes print a full Python traceback. Keep what came before it and its
    last line (the exception), which is what a reader needs."""
    head, sep, tb = out.partition("Traceback (most recent call last):")
    if not sep:
        return out
    last = tb.strip().splitlines()[-1] if tb.strip() else ""
    return "\n".join(x for x in (head.strip(), last) if x)


def clean(text: str) -> str:
    """Strip colour codes and dincli's banner and footer lines."""
    text = _ANSI.sub("", text)
    lines = [l.rstrip() for l in text.splitlines() if not _NOISE.match(l.strip())]
    return "\n".join(lines).strip()
