# din-agent: how it works

This guide explains how din-agent is built, how it runs, how an AI model uses it, and why it was designed this way. For install and setup, see the [README](../README.md).

- [1. What din-agent is](#1-what-din-agent-is)
- [2. How it runs](#2-how-it-runs)
- [3. How an AI model uses it](#3-how-an-ai-model-uses-it)
- [4. Design decisions](#4-design-decisions)
- [5. Code tour](#5-code-tour)
- [6. Safety](#6-safety)
- [7. Tests](#7-tests)
- [8. Limits and roadmap](#8-limits-and-roadmap)

## 1. What din-agent is

din-agent is an [MCP](https://modelcontextprotocol.io) (Model Context Protocol) server for [DIN DevNet](https://github.com/InfiniteZeroFoundation/DevNet), a federated-learning network coordinated by smart contracts on Optimism Sepolia. MCP is an open standard that lets an AI app discover and call tools that run outside the model.

din-agent **has no AI model inside it** and needs no API key. The "agent" is whichever MCP client you connect it to (Claude Code, Claude Desktop, VS Code, Cursor and others). That client's model reads the tool descriptions, decides which tools to call, and turns the results into an answer.

```text
 You --chat--> MCP client + its model --tool calls--> din-agent --> DIN DevNet
              (Claude Code, Desktop,                 (this repo)   |- subgraph (The Graph)
               VS Code, Cursor, ...)                               |- dincli (the DevNet CLI)
                                                                   '- contracts on Optimism Sepolia
```

| Layer | What it does | Who provides it |
|---|---|---|
| MCP client + model | Chat UI. The model picks tools and writes the answer. | Any MCP-capable app |
| din-agent | Read-only tools; picks a data source; formats results as text. | This repo |
| DIN DevNet | Smart contracts, the `dincli` CLI, and the subgraph indexer. | [DevNet repo](https://github.com/InfiniteZeroFoundation/DevNet) |

### Words used in this guide

- **Model**: a machine-learning model registered on DIN for federated training (not the AI chat model; this guide says "AI model" for that).
- **GI (global iteration)**: one training round of a registered model. A GI moves through 29 states, from `AwaitingDINTaskAuditorToBeSet` (0) to `GIended` (28).
- **Auditors**: participants who score the clients' submitted local models. They are grouped into **batches**, and each batch scores a subset of the models.
- **Commit-reveal**: auditors first commit a hash of their scores, then reveal the scores in a later phase, so no one can copy another auditor's scores.
- **Subgraph**: a GraphQL index of the DIN contracts' events, served by a [graph-node](https://github.com/graphprotocol/graph-node).

## 2. How it runs

din-agent uses the **stdio transport**. The MCP client starts it as a child process and exchanges JSON-RPC 2.0 messages over its stdin and stdout. It opens no network port, and it lives as long as the client session.

```text
 client session starts
   |-- spawns:  uv --directory /path/to/din-agent run din-agent    (env vars from the client config)
   |
   |-- stdin/stdout <-> JSON-RPC:  initialize -> tools/list -> tools/call ... tools/call
   |                                                              |
   |                                       din-agent may spawn:   |-- HTTP POST to the subgraph
   |                                                              '-- dincli subprocess (stdin closed)
 session ends -> client closes the pipe -> din-agent exits
```

Because the server is a long-running process, it keeps the code it loaded at startup. **Code changes show up only in a new client session**, or after reconnecting the server (`/mcp` in Claude Code).

## 3. How an AI model uses it

The AI model never runs din-agent itself. The client is the go-between:

```text
 1. initialize    client -> din-agent   protocol version
                  din-agent -> client   name, capabilities, short instructions text
 2. tools/list    client -> din-agent
                  din-agent -> client   each tool: name, description, input schema, annotations
 3. the client puts the tool definitions into the AI model's context
 4. the user asks a question
 5. the AI model answers with a tool call, e.g.  gi_participants({"model_id": 0})
 6. tools/call    client -> din-agent   din-agent queries the subgraph or runs dincli, returns text
 7. the client gives the result to the AI model
 8. the AI model calls another tool (back to 5) or writes the answer
```

### What the AI model sees

Everything the AI model knows about a tool comes from its definition. This is `gi_state` as `tools/list` returns it (trimmed):

```json
{
  "name": "gi_state",
  "description": "Show the state of a global iteration (training round) for a model: its phase and whether it has ended. Leave gi empty for the model's latest round. Uses the subgraph when configured, otherwise dincli.",
  "inputSchema": {
    "type": "object",
    "required": ["model_id"],
    "properties": {
      "model_id": {"type": "integer"},
      "gi":       {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": null},
      "network":  {"anyOf": [{"type": "string"},  {"type": "null"}], "default": null}
    }
  },
  "annotations": {"readOnlyHint": true, "destructiveHint": false, "openWorldHint": true}
}
```

The MCP Python SDK builds this from the Python function: the function name becomes the tool name, the docstring becomes the description, and the type hints become the input schema. So **the docstring is effectively a prompt**, and the tools are written with that in mind:

- **Descriptions steer tool choice.** "Leave gi empty for the model's latest round" is why the AI model calls `gi_state(model_id=0)` instead of guessing a GI number.
- **Results are plain text for a reader.** State numbers come with their names ("state 15 = LMSevaluationStarted"), so the AI model doesn't need to know the enum.
- **Every result names its source**, and for the subgraph, the indexed block and its age.
- **Gaps are stated, not hidden** (see [4.4](#44-say-unknown-not-zero)).
- **Errors are explanations.** A failed call returns both reasons (subgraph and dincli), so the AI model can tell the user what to fix.

### Worked example

This is a real run with Claude Code (16 Dec 2026), with only din-agent's tools allowed. The [demo GIF](din-agent-demo.gif) replays it.

> **Question:** Which training round is DIN model 0 in, and how many auditors are evaluating it?

1. The AI model called `gi_state({"model_id": 0})`. The subgraph was 177 minutes behind, so din-agent skipped it and ran `dincli`: GI 1, state 15, `LMSevaluationStarted`.
2. It called `gi_participants({"model_id": 0})`, again answered by `dincli`: 12 aggregators, 9 auditors, 3 auditor batches.
3. It answered: model 0 is in GI 1, in the evaluation phase; 9 auditors in 3 batches of 3, each batch scoring 3 of the 9 client models; no model's evaluation is finalized yet, and which auditors have submitted scores can't be seen from this source; the data came from the contracts via `dincli` because the subgraph was about 3 hours behind.

### Without a chat app

Any MCP client library can drive the server. With the MCP Python SDK:

```python
import asyncio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main():
    params = StdioServerParameters(command="uv",
        args=["--directory", "/path/to/din-agent", "run", "din-agent"])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as s:
            await s.initialize()
            tools = await s.list_tools()
            print([t.name for t in tools.tools])
            r = await s.call_tool("gi_state", {"model_id": 0})
            print(r.content[0].text)

asyncio.run(main())
```

## 4. Design decisions

### 4.1 Subgraph first, dincli as the fallback

| Source | Strengths | Weaknesses |
|---|---|---|
| Subgraph | Fast; one query gets a whole round; has history; needs no wallet | Can lag behind the chain; indexes one deployment |
| `dincli` | Reads the contracts directly, so it is current | Slower (one RPC-backed command per question); some read commands load the wallet (see 4.5) |

Every read tool follows the same pattern: **validate input, try the subgraph, fall back to dincli, and say which source answered.** The subgraph is skipped when it isn't configured, fails, is stale, hasn't indexed the requested data, indexes a different network, or indexes a different deployment from dincli's. The reason is passed on in the answer, e.g. `source: dincli (subgraph skipped: subgraph is stale: ...)`.

`DIN_SUBGRAPH_URL` has no default, the same rule `dincli dinrep` uses: a subgraph indexes one deployment, and a guessed URL could answer for the wrong one.

### 4.2 Don't trust "synced": check freshness

A graph-node can stall and still report itself healthy. In one case its RPC provider rate-limited it (HTTP 429), and it stopped about 17,500 blocks (about 9.7 hours) behind. Its status still said `synced: true, health: healthy`, because its own view of the chain head was stale too.

So every subgraph query also asks for `_meta { block { number timestamp } }`, and `check_fresh()` compares that block's time with the current time. If the data is older than `DIN_SUBGRAPH_MAX_LAG_S` (default 600 s), the subgraph counts as unavailable and the tool falls back to dincli.

That time still comes from the indexer's own data. So `check_fresh()` also asks an RPC node for the chain's latest block (`eth_blockNumber`) and compares it with the indexed block number. More than `DIN_SUBGRAPH_MAX_LAG_BLOCKS` behind (default 300, about 10 minutes on Optimism Sepolia's 2-second blocks) also counts as stale. The RPC is `DIN_RPC_URL`, or the same one `dincli` uses (from the `.env` in `DIN_DINCLI_CWD`). If no RPC is available, only the time check runs and the answer says the chain head wasn't checked. Since RPC URLs usually carry an API key, error messages never include the URL. (Suggested by a reader of the launch post: "synced" is a claim, not a proof.) The same risk in `dincli dinrep` is tracked upstream as [DevNet #420](https://github.com/InfiniteZeroFoundation/DevNet/issues/420).

### 4.3 Never mix two deployments

Several DIN deployments can live on the same chain. In one case, `dincli` carried DevNet 1.0 contract addresses while the subgraph indexed a newer test deployment. The two sources gave different GI numbers, and nothing reported an error.

`deployment.py` guards against this. It compares the contracts the subgraph has indexed events from with the addresses `dincli system din-info` reports. The **Coordinator** address decides, because a redeploy can keep the old staking contract. On a mismatch, the subgraph is not used and the answer says why. The check runs once per network per server process. When it can't compare (dincli fails, or the subgraph has indexed nothing yet), it passes: there is no second source to contradict the subgraph.

### 4.4 Say "unknown", not zero

`dincli` currently has no command that shows which auditors have committed or revealed scores. During the commit phase, `lms-evaluation show` reports `Evaluated = False` for every model, because a model's `evaluated` flag is set only when its evaluation is finalized, in the reveal phase.

An AI model reading only that table will conclude that "probably no auditor has acted yet", which can be wrong. So when `gi_participants` answers from `dincli`, it adds a "Limits of this source" note: commit and reveal status is **unknown here, not zero**. The subgraph path reports exact commit and reveal counts per batch. Upstream, [DevNet #422](https://github.com/InfiniteZeroFoundation/DevNet/pull/422) adds Committed and Revealed counts to `lms-evaluation show`.

### 4.5 Never touch the wallet

Released `dincli` loads the wallet, and asks for its password, even for some read-only commands. Over stdio this is dangerous: the server's stdin carries the client's JSON-RPC messages, so a password prompt could read them.

din-agent runs `dincli` with stdin closed, and if the output contains a password prompt it returns an error instead of answering. The upstream fix, so read-only commands skip the wallet, is [DevNet #417](https://github.com/InfiniteZeroFoundation/DevNet/issues/417) / [PR #418](https://github.com/InfiniteZeroFoundation/DevNet/pull/418). Until it merges, the `dincli` fallback needs a `dincli` built from that branch (`DIN_DINCLI` can point at it).

### 4.6 Run dincli as a subprocess, not as a library

din-agent runs `dincli` as a separate program instead of importing it. The command line is a stable interface, it's the same set of commands users run by hand, and the wallet loading and crashes stay in another process.

## 5. Code tour

```text
src/din_agent/
  server.py          MCP server: tool definitions, input validation, source fallback
  subgraph.py        GraphQL queries to the subgraph, freshness check, GI state names
  dincli_runner.py   safe subprocess wrapper around dincli
  deployment.py      refuses to mix two different DIN deployments
  chain.py           asks an RPC node for the chain head (eth_blockNumber)
tests/               unit tests (no chain, no RPC, no real subgraph)
```

### server.py

| Part | What it does |
|---|---|
| Module docstring | States the source priority: subgraph, then dincli; writes, later, through dincli only. |
| `NETWORKS`, `READ_ONLY` | The known networks (`local`, `sepolia_op_devnet`), and MCP annotations telling clients the tools change nothing. |
| `MCPServer(...)` | The server object. Its `instructions` text reaches the client on connect. |
| `_network()` | Rejects unknown networks before any query or subprocess runs. |
| `_call()` | For dincli-only tools: turns a `DincliError` into a `ToolError`, which the AI model sees as an error result, not a crash. |
| `dincli_version`, `din_contracts` | Thin wrappers over `dincli version` and `dincli system din-info`. |
| `gi_state` | Validate, then: network check, deployment check, subgraph. On `SubgraphUnavailable`, keep the reason, run dincli, and report both. |
| `gi_participants` | Same pattern. Its fallback runs four `dincli model-owner ... show` commands, drops repeated context lines, keeps partial results if one command fails, and adds the "unknown, not zero" note. |
| `list_models` | Subgraph only: no dincli command lists models. |
| `main()` | `server.run()` on the stdio transport. |

### subgraph.py

| Part | What it does |
|---|---|
| `TIMEOUT_S`, `MAX_LAG_S` | 10 s per query; data older than 600 s (configurable) is stale. |
| `GI_STATES` | A copy of the `GIstates` enum from DevNet's `DINShared.sol`; list index = state value. A test fails if it drifts. |
| `SubgraphUnavailable` | The one exception for every reason not to use the subgraph, so callers handle a single type. |
| `url()`, `indexed_network()`, `check_network()` | Read the settings. If a call names a network the subgraph doesn't index, skip it. |
| `state_name()` | State number to name, or `unknown(n)` for a value newer than the copy. |
| `query()` | POSTs the GraphQL. HTTP errors, bad JSON and GraphQL errors all become `SubgraphUnavailable`. |
| `check_fresh()` | Reads `_meta.block`; too old by the clock, too far behind the chain head, or missing raises. Returns the "indexed up to block N, chain head M" note. |
| `gi_state()` | One query for `_meta` plus the model's given or latest GI. A missing model or GI raises, so dincli can try. |
| `list_models()` | Newest models with their latest GI and flags. |
| `gi_participants()` | One query for registrations, batches, score commitments and local model submissions; counts the distinct auditors who committed, revealed and have recorded scores. |

### dincli_runner.py

| Part | What it does |
|---|---|
| `ALLOWED` | Maps each tool command to a fixed dincli argument prefix. These are the only commands that can run. |
| `DincliError` | One exception for missing, timed-out, failed or password-prompting dincli. |
| `run()` | Finds dincli (`DIN_DINCLI` or `PATH`), runs it in `DIN_DINCLI_CWD`, builds the argument list (never a shell string), runs it with stdin closed, a 60 s timeout and `COLUMNS=250`, then checks for a password prompt and the exit code. |
| `clean()`, `short_error()` | Strip colour codes and banner lines; shorten a crash to the text before the traceback plus its last line. |

`COLUMNS=250` exists because dincli draws tables sized to the terminal. With no terminal they wrap at 80 columns and split addresses across lines.

### deployment.py

| Part | What it does |
|---|---|
| `subgraph_addresses()` | The contracts that emitted the subgraph's indexed events (the `sourceContract` field). |
| `dincli_addresses()` | Coordinator, Staking Contract and Registry from `dincli system din-info`. |
| `check()` | Runs the comparison once per network (cached) and raises `SubgraphUnavailable` on a mismatch. |
| `_mismatch()` | The comparison. A subgraph failure propagates uncached, so it is retried on the next call. |

### chain.py

| Part | What it does |
|---|---|
| `rpc_url()` | `DIN_RPC_URL`, or the last `SEPOLIA_OP_DEVNET_RPC_URL` in the `.env` in `DIN_DINCLI_CWD` (the RPC dincli uses). |
| `head_block()` | `eth_blockNumber` with a 5 s timeout. Any failure raises `ChainUnavailable` with the error type only, never the URL. |

## 6. Safety

| Rule | How it is enforced |
|---|---|
| Read-only | Every tool is annotated read-only and non-destructive. No code path signs or sends a transaction. |
| Public data only | Everything the tools read is public on-chain data, so no DIN role is needed. Sensitive data, such as audit test sets, is protected on-chain by encryption and commit-reveal, not by hiding reads. |
| No secrets | No tool accepts a key or password. dincli's stdin is closed, and a password prompt is reported as an error. |
| No command injection | Seven allow-listed commands; arguments passed as a list, never through a shell. |
| Validated input | Known networks only; non-negative IDs; `limit` between 1 and 100. |
| No silent stale or mixed data | Freshness check, deployment check, and every answer names its source. |

## 7. Tests

`uv run pytest` runs 40 unit tests. They replace `subprocess.run` and `httpx.post` with fakes, so they never touch a chain, an RPC endpoint or a real subgraph.

| File | Covers |
|---|---|
| `test_tools.py` | The dincli path builds the exact arguments; stdin closed and `COLUMNS=250` on every call; bad networks and negative IDs rejected; non-allow-listed commands refused; failures and timeouts become errors; a password prompt is reported, not answered; `DIN_DINCLI` and `DIN_DINCLI_CWD` are respected. |
| `test_subgraph.py` | State names; fallback when the subgraph is down, returns GraphQL errors, hasn't indexed the GI, or is stale; `list_models`; missing block time is not trusted; `gi_participants` commit and reveal counts, partial dincli failure, all sources failing, and the "unknown, not zero" note. |
| `test_deployment.py` | Same deployment uses the subgraph; a different one falls back and says why; `list_models` refuses on a mismatch; dincli runs once per network; no dincli or an empty subgraph can't contradict. |
| `test_chain.py` | The RPC URL from `DIN_RPC_URL` or dincli's `.env` (last entry wins); `eth_blockNumber` parsing; RPC errors never show the URL; close to the head is fresh; far behind is stale even when the clock check passes; no RPC falls back to the time check and says so. |
| `test_gi_states.py` | `GI_STATES` matches `DINShared.sol` on DevNet's develop branch (skipped when offline). |

## 8. Limits and roadmap

Current limits:

- The `dincli` fallback, and the deployment check, need DevNet [PR #418](https://github.com/InfiniteZeroFoundation/DevNet/pull/418) until it merges.
- `list_models` needs the subgraph; there is no fallback.
- The `dincli` path can't show commit and reveal progress until [PR #422](https://github.com/InfiniteZeroFoundation/DevNet/pull/422) merges.
- stdio only; no remote (HTTP) transport yet.

Roadmap:

| Step | What it adds |
|---|---|
| 1. Read (now) | Round status, participants, models, contract addresses |
| 2. Explain | Decode a failed transaction's revert reason with the DevNet ABIs; answer protocol questions from the DevNet docs |
| 3. Act | Register, stake, submit a model: the assistant proposes the exact `dincli` command, the user confirms, and `dincli` signs with the user's wallet. din-agent never holds keys. |
| 4. Remote | HTTP transport with authentication |
