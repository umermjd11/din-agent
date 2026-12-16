"""Tier 1 #5: GI_STATES is a hand copy of DINShared.sol's GIstates enum. Fail when they drift.

Reads DIN_DEVNET_SHARED_SOL (a local path to DINShared.sol) if set, otherwise
DevNet's develop branch on GitHub. Skips only when neither can be read (offline).
"""

import os
import re
from pathlib import Path

import httpx
import pytest

from din_agent.subgraph import GI_STATES

UPSTREAM = ("https://raw.githubusercontent.com/InfiniteZeroFoundation/DevNet/"
            "develop/foundry/src/DINShared.sol")


def parse_enum(source: str, name: str = "GIstates") -> list[str]:
    body = re.search(rf"enum\s+{name}\s*\{{(.*?)\}}", source, re.DOTALL)
    assert body, f"enum {name} not found"
    text = re.sub(r"//[^\n]*|/\*.*?\*/", "", body.group(1), flags=re.DOTALL)
    return [v.strip() for v in text.split(",") if v.strip()]


def test_parse_enum_ignores_comments():
    src = "enum GIstates {\n  A, // 0\n  // note, with comma\n  B, /* x, y */ C\n}"
    assert parse_enum(src) == ["A", "B", "C"]


def test_gi_states_match_devnet():
    local = os.environ.get("DIN_DEVNET_SHARED_SOL")
    if local:
        source = Path(local).read_text()
    else:
        try:
            resp = httpx.get(UPSTREAM, timeout=10)
            resp.raise_for_status()
        except httpx.HTTPError as e:
            pytest.skip(f"can't read DINShared.sol: {e}")
        source = resp.text
    assert GI_STATES == parse_enum(source), "GI_STATES drifted from DINShared.sol; update subgraph.py"
