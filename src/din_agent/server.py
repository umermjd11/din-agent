"""MCP server that lets an AI assistant read DIN DevNet state through dincli.

Version 0: read-only tools only. Nothing here signs or sends a transaction,
and no tool ever receives a wallet, key or password.

Data source priority for reads:
  1. the subgraph (DIN_SUBGRAPH_URL): no wallet needed, fast, has history;
  2. dincli, when the subgraph isn't configured, fails, is stale, hasn't indexed the
     data yet, or indexes a different deployment from dincli's (deployment.py).
Writes (later) will go through dincli only.
"""

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from din_agent import deployment, dincli_runner, subgraph
from din_agent.dincli_runner import DincliError
from din_agent.subgraph import SubgraphUnavailable

NETWORKS = {"local", "sepolia_op_devnet"}
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=True)

server = MCPServer(
    name="din-agent",
    instructions=(
        "Tools for the DIN (InfiniteZero) DevNet, a federated-learning network coordinated "
        "by smart contracts. All tools are read-only. A 'GI' is a global iteration "
        "(one training round) of a registered model."
    ),
)


def _network(network: str | None) -> str | None:
    if network is not None and network not in NETWORKS:
        raise ToolError(f"unknown network {network!r}; use one of {sorted(NETWORKS)}")
    return network


def _call(command: str, args: list[str] | None = None, network: str | None = None) -> str:
    try:
        return dincli_runner.run(command, args, _network(network))
    except DincliError as e:
        raise ToolError(str(e)) from e


@server.tool(annotations=READ_ONLY)
def dincli_version() -> str:
    """Return the installed dincli version."""
    return _call("version")


@server.tool(annotations=READ_ONLY)
def din_contracts(network: str | None = None) -> str:
    """List the DIN platform contract addresses (coordinator, token, stake, registry, ...)
    on the given network, or on dincli's configured default network."""
    return _call("din_info", network=network)


@server.tool(annotations=READ_ONLY)
def gi_state(model_id: int, gi: int | None = None, network: str | None = None) -> str:
    """Show the state of a global iteration (training round) for a model:
    its phase and whether it has ended. Leave gi empty for the model's latest round.
    Uses the subgraph when configured, otherwise dincli."""
    if model_id < 0 or (gi is not None and gi < 0):
        raise ToolError("model_id and gi must be non-negative integers")
    network = _network(network)
    try:
        subgraph.check_network(network)
        deployment.check(network or subgraph.indexed_network())
        return subgraph.gi_state(model_id, gi)
    except SubgraphUnavailable as e:
        reason = str(e)
    args = [str(model_id)] + (["--gi", str(gi)] if gi is not None else [])
    try:
        out = dincli_runner.run("gi_state", args, network)
    except DincliError as e:
        raise ToolError(f"subgraph: {reason}\ndincli: {e}") from e
    return f"{out}\nsource: dincli (subgraph skipped: {reason})"


@server.tool(annotations=READ_ONLY)
def gi_participants(model_id: int, gi: int | None = None, network: str | None = None) -> str:
    """Who is taking part in a training round (GI): registered aggregators and auditors,
    the auditor batches and which auditors have submitted scores, and the clients'
    submitted local models with their evaluation results. Leave gi empty for the latest
    round. Uses the subgraph when configured and fresh, otherwise dincli."""
    if model_id < 0 or (gi is not None and gi < 0):
        raise ToolError("model_id and gi must be non-negative integers")
    network = _network(network)
    try:
        subgraph.check_network(network)
        deployment.check(network or subgraph.indexed_network())
        return subgraph.gi_participants(model_id, gi)
    except SubgraphUnavailable as e:
        reason = str(e)

    args = [str(model_id)] + (["--gi", str(gi)] if gi is not None else [])
    sections, errors, seen_context = [], [], set()
    for command, title in [("gi_aggregators", "Registered aggregators"),
                           ("gi_auditors", "Registered auditors"),
                           ("auditor_batches", "Auditor batches"),
                           ("lms_evaluation", "Local model submissions and evaluation")]:
        try:
            out = dincli_runner.run(command, args, network)
        except DincliError as e:
            errors.append(f"{title}: {e}")
            continue
        # Each command repeats the same context lines ("✓ Model ID: 0", contract
        # addresses, current GI). Keep each one only the first time it appears.
        lines = [l for l in out.splitlines() if not (l.startswith("✓ ") and l in seen_context)]
        seen_context.update(l for l in lines if l.startswith("✓ "))
        sections.append(f"## {title}\n" + "\n".join(lines))
    if not sections:
        raise ToolError(f"subgraph: {reason}\ndincli: " + "\n".join(errors))
    body = "\n\n".join(sections + ([f"## Not available\n" + "\n".join(errors)] if errors else []))
    note = ("## Limits of this source\n"
            "Scoring is commit-reveal. dincli has no command that shows which auditors have "
            "committed or revealed scores, so that is unknown here (not zero). A model's "
            "Evaluated flag turns on only when its evaluation is finalized, so 'Evaluated = False' "
            "does not mean no auditor has acted. The subgraph path reports commit and reveal counts.")
    return f"{body}\n\n{note}\n\nsource: dincli (subgraph skipped: {reason})"


@server.tool(annotations=READ_ONLY)
def list_models(limit: int = 20) -> str:
    """List registered models, newest first, with each model's latest training round
    and its state. Needs the subgraph (DIN_SUBGRAPH_URL)."""
    if not 1 <= limit <= 100:
        raise ToolError("limit must be between 1 and 100")
    try:
        deployment.check(subgraph.indexed_network())
        return subgraph.list_models(limit)
    except SubgraphUnavailable as e:
        raise ToolError(f"list_models needs the subgraph: {e}") from e


def main() -> None:
    server.run()  # stdio transport: the MCP client starts this process


if __name__ == "__main__":
    main()
