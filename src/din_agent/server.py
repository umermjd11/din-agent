"""MCP server that lets an AI assistant read DIN DevNet state through dincli.

Version 0: read-only tools only. Nothing here signs or sends a transaction,
and no tool ever receives a wallet, key or password.

Data source priority for reads:
  1. the subgraph (DIN_SUBGRAPH_URL): no wallet needed, fast, has history;
  2. dincli, when the subgraph isn't configured, fails, is stale, hasn't indexed the
     data yet, or indexes a different deployment from dincli's (deployment.py).
Writes (later) will go through dincli only.
"""

import os
import re
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as pkg_version

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from din_agent import deployment, dincli_runner, http_transport, subgraph
from din_agent.dincli_runner import DincliError
from din_agent.subgraph import SubgraphUnavailable

try:
    __version__ = pkg_version("din-agent")
except PackageNotFoundError:
    __version__ = "unknown"

NETWORKS = {"local", "sepolia_op_devnet"}
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=True)

server = MCPServer(
    name="din-agent",
    version=__version__,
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


def _table_cells(line: str) -> list[str]:
    """Cells of one rich-table row: '│ a │ b │' -> ['a', 'b']."""
    return [c.strip() for c in line.replace("┃", "│").strip().strip("│").split("│")]


def _commit_reveal_progress(lms_output: str) -> str | None:
    """Per-model Committed/Revealed counts from `lms-evaluation show` (DevNet PR #422).

    Returns None when that dincli build predates the columns, so the caller can say
    the progress is unknown instead of implying it is zero.
    """
    lines = lms_output.splitlines()
    header = None
    for line in lines:
        if "│" in line or "┃" in line:
            cells = _table_cells(line)
            if {"Model Index", "Committed", "Revealed"} <= set(cells):
                header = cells
                break
    if header is None:
        return None

    model_col = header.index("Model Index")
    committed_col = header.index("Committed")
    revealed_col = header.index("Revealed")
    rows = []
    for line in lines:
        if not line.lstrip().startswith(("│", "┃")):
            continue
        cells = _table_cells(line)
        if cells == header:
            continue
        if len(cells) == len(header):
            rows.append(
                f"  - model {cells[model_col]}: {cells[committed_col]} committed, "
                f"{cells[revealed_col]} revealed"
            )
    if not rows:
        return None
    return "dincli reports these per model (committed/revealed of its batch's auditors):\n" + "\n".join(rows)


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
    the auditor batches, how far each model's commit/reveal has progressed, and the clients'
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
    lms_out = None
    for command, title in [("gi_aggregators", "Registered aggregators"),
                           ("gi_auditors", "Registered auditors"),
                           ("auditor_batches", "Auditor batches"),
                           ("lms_evaluation", "Local model submissions and evaluation")]:
        try:
            out = dincli_runner.run(command, args, network)
        except DincliError as e:
            errors.append(f"{title}: {e}")
            continue
        if command == "lms_evaluation":
            lms_out = out
        # Each command repeats the same context lines ("✓ Model ID: 0", contract
        # addresses, current GI). Keep each one only the first time it appears.
        lines = [l for l in out.splitlines() if not (l.startswith("✓ ") and l in seen_context)]
        seen_context.update(l for l in lines if l.startswith("✓ "))
        sections.append(f"## {title}\n" + "\n".join(lines))
    if not sections:
        raise ToolError(f"subgraph: {reason}\ndincli: " + "\n".join(errors))
    body = "\n\n".join(sections + (["## Not available\n" + "\n".join(errors)] if errors else []))
    progress = _commit_reveal_progress(lms_out) if lms_out is not None else None
    if progress is None:
        progress = ("lms-evaluation did not run, so commit/reveal progress is unknown (not zero)."
                    if lms_out is None else
                    "this dincli build does not report commit/reveal counts (the subgraph path does), "
                    "so progress is unknown here (not zero).")
    note = ("## Commit/reveal progress\n"
            f"{progress}\n"
            "Evaluated turns on only when evaluation is finalized, so 'Evaluated = False' during "
            "the commit/reveal window does not mean no auditor has acted.")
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


@server.tool(annotations=READ_ONLY)
def my_status(
    address: str, model_id: int, gi: int | None = None, network: str | None = None
) -> str:
    """Show an address's roles, batch assignments, submissions, and commit/reveal state
    for a model's GI. Leave gi empty for the latest round. Needs the subgraph."""
    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", address.strip()):
        raise ToolError("address must be a 20-byte 0x-prefixed hexadecimal address")
    if model_id < 0 or (gi is not None and gi < 0):
        raise ToolError("model_id and gi must be non-negative integers")
    network = _network(network)
    try:
        subgraph.check_network(network)
        deployment.check(network or subgraph.indexed_network())
        return subgraph.my_status(address.strip().lower(), model_id, gi)
    except SubgraphUnavailable as e:
        raise ToolError(f"my_status needs the subgraph: {e}") from e


def main() -> None:
    transport = os.environ.get("DIN_AGENT_TRANSPORT", "stdio")
    if transport == "stdio":
        server.run(transport="stdio")
        return
    if transport != "streamable-http":
        raise RuntimeError("DIN_AGENT_TRANSPORT must be 'stdio' or 'streamable-http'")

    host = os.environ.get("DIN_AGENT_HOST", "127.0.0.1")
    allowed_hosts = [
        value.strip()
        for value in os.environ.get("DIN_AGENT_ALLOWED_HOSTS", "").split(",")
        if value.strip()
    ]
    allowed_origins = [
        value.strip()
        for value in os.environ.get("DIN_AGENT_ALLOWED_ORIGINS", "").split(",")
        if value.strip()
    ]
    try:
        port = int(os.environ.get("DIN_AGENT_PORT", "8080"))
    except ValueError as e:
        raise RuntimeError("DIN_AGENT_PORT must be an integer") from e
    if not 1 <= port <= 65535:
        raise RuntimeError("DIN_AGENT_PORT must be between 1 and 65535")

    app = http_transport.create_http_app(
        server,
        os.environ.get("DIN_AGENT_BEARER_TOKEN", ""),
        host,
        allowed_hosts,
        allowed_origins,
    )
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
