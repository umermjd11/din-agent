"""Ask the chain itself for its latest block.

A subgraph's "synced" status is its own claim: a stalled graph-node can report
itself synced while hours behind. Comparing the block it has indexed with the
chain head from an RPC node measures the lag without trusting the indexer.

RPC URLs usually carry an API key, so no message here ever includes the URL.
"""

import os
import re
from pathlib import Path

import httpx

TIMEOUT_S = 5
# The key dincli reads from ./.env for the DevNet chain (Optimism Sepolia).
DINCLI_ENV_KEY = "SEPOLIA_OP_DEVNET_RPC_URL"


class ChainUnavailable(RuntimeError):
    """No RPC URL is configured, or the RPC request failed."""


def rpc_url() -> str | None:
    """DIN_RPC_URL if set; otherwise the RPC URL dincli uses, from the .env in DIN_DINCLI_CWD."""
    url = os.environ.get("DIN_RPC_URL", "").strip()
    if url:
        return url
    cwd = os.environ.get("DIN_DINCLI_CWD")
    env_file = Path(cwd) / ".env" if cwd else None
    if env_file is None or not env_file.is_file():
        return None
    found = None
    for line in env_file.read_text().splitlines():
        m = re.match(rf"\s*{DINCLI_ENV_KEY}\s*=\s*['\"]?([^'\"\s#]+)", line)
        if m:
            found = m.group(1)  # the last one wins, as in python-dotenv, which dincli uses
    return found


def head_block() -> int:
    """The chain's latest block number (eth_blockNumber)."""
    url = rpc_url()
    if url is None:
        raise ChainUnavailable("no RPC URL (set DIN_RPC_URL)")
    try:
        resp = httpx.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "eth_blockNumber", "params": []},
                          timeout=TIMEOUT_S)
        resp.raise_for_status()
        return int(resp.json()["result"], 16)
    except Exception as e:  # noqa: BLE001 - any failure means "can't check"; never echo the URL
        raise ChainUnavailable(f"RPC request failed ({type(e).__name__})") from None
