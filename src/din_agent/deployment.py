"""Check that the subgraph and dincli read the same DIN deployment.

Found 16 Dec 2026: dincli read DevNet 1.0 while the subgraph indexed the 2.0
candidate, on the same chain, and nothing flagged it. Answers mixed from the two
were wrong without saying so. The chain alone can't tell the deployments apart,
but their contract addresses can.

The subgraph records the platform contracts that emitted its events (e.g.
SlasherRegistration.sourceContract is DinCoordinator or DinValidatorStake).
dincli's `system din-info` prints the addresses it uses. If dincli's Coordinator
is not among the subgraph's contracts, the two read different deployments (a
redeploy may keep e.g. the staking contract, so the coordinator decides), and
the subgraph is not used.
"""

import re

from din_agent import dincli_runner, subgraph
from din_agent.dincli_runner import DincliError
from din_agent.subgraph import SubgraphUnavailable

# din-info lines whose addresses the subgraph can also see.
_DINCLI_ROLES = re.compile(r"^(Coordinator|Staking Contract|Registry):\s*(0x[0-9a-fA-F]{40})\s*$", re.MULTILINE)

# (endpoint, network) -> None (checked: match, or could not be checked) or mismatch reason.
# Keyed by endpoint so switching between local and live subgraphs never reuses stale results.
_cache: dict[tuple[str, str | None], str | None] = {}


def subgraph_addresses() -> set[str]:
    data = subgraph.query("""{
      slasherRegistrations(first: 100) { sourceContract }
      feeRouterUpdates(first: 100) { sourceContract }
    }""")
    rows = (data.get("slasherRegistrations") or []) + (data.get("feeRouterUpdates") or [])
    return {r["sourceContract"].lower() for r in rows if r.get("sourceContract")}


def dincli_addresses(network: str | None) -> dict[str, str]:
    out = dincli_runner.run("din_info", network=network)
    return {role: addr.lower() for role, addr in _DINCLI_ROLES.findall(out)}


def check(network: str | None) -> None:
    """Raise SubgraphUnavailable if the subgraph indexes a different deployment from
    the one dincli (the fallback, and later the write path) uses on this network.
    Passes when they match, and also when it can't tell (no dincli, or nothing
    indexed yet): then there is no second source to contradict the subgraph."""
    env_name = subgraph.url_env_name()
    endpoint = subgraph.url()
    if endpoint is None:
        raise SubgraphUnavailable(f"{env_name} is not set")
    key = (endpoint, network)
    if key not in _cache:
        _cache[key] = _mismatch(network, env_name)
    if _cache[key]:
        raise SubgraphUnavailable(_cache[key])


def _mismatch(network: str | None, env_name: str) -> str | None:
    indexed = subgraph_addresses()  # SubgraphUnavailable propagates, uncached
    if not indexed:
        return None
    try:
        used = dincli_addresses(network)
    except DincliError:
        return None
    key = {used["Coordinator"]} if "Coordinator" in used else set(used.values())
    if not key or key & indexed:
        return None
    shown = ", ".join(f"{role} {addr}" for role, addr in used.items())
    return (f"the subgraph and dincli read different DIN deployments: dincli uses {shown}, "
            f"but the subgraph indexes {', '.join(sorted(indexed))}. Not mixing them. Point "
            f"{env_name} and dincli's din_info.json at the same deployment.")
