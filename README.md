# din-agent

**Work with the DIN / InfiniteZero DevNet by talking to an AI assistant, instead of typing `dincli` commands.**

![Claude Code answering a DevNet question through din-agent](docs/din-agent-demo.gif)

*A real run (16 Dec 2026), replayed faster: Claude Code with only din-agent's tools allowed. The subgraph was 3 hours behind, so din-agent read the contracts through `dincli` and said so.*

`din-agent` is an [MCP](https://modelcontextprotocol.io) (Model Context Protocol) server. It gives AI assistants a set of tools for [DIN DevNet](https://github.com/InfiniteZeroFoundation/DevNet), a federated-learning network coordinated by smart contracts. You connect it to an MCP client such as Claude Code, Claude Desktop, VS Code or Cursor, ask questions in plain language, and the assistant calls the tools to get the answers.

> **Status: v0, early.** Read-only tools only. Nothing signs or sends a transaction, and din-agent never asks for or stores a wallet, private key or password.

## How it works

For the full picture (design decisions, a code tour, safety and tests), see **[docs/guide.md](docs/guide.md)**.

```
 You ──chat──▶ MCP client + its LLM ──tool calls──▶ din-agent ──▶ DIN DevNet
              (Claude Code, Desktop,                (this repo)    ├─ subgraph (The Graph)
               VS Code, Cursor, ...)                               ├─ dincli
                                                                   └─ contracts on Optimism Sepolia
```

| Layer | What it is | Where it comes from |
|---|---|---|
| **MCP client + LLM** | The app you chat in. Its model decides which tool to call. | Any MCP-capable app, with any model |
| **din-agent** | The tools: read DIN data, and later prepare `dincli` actions | **This repo** |
| **DIN DevNet** | Smart contracts, the `dincli` CLI and the subgraph indexer | [DevNet repo](https://github.com/InfiniteZeroFoundation/DevNet) |

din-agent has **no built-in LLM** and needs no API key. It works with whatever model your MCP client uses.

### Example

What a session looks like. ✅ marks tools tested against DevNet; 🟡 marks implemented tools with an upstream dependency; 🔜 marks planned ones.

> **You:** What's happening with model 0's training round?
> **Assistant:** *(calls `gi_state` ✅)* Model 0 is in GI 1, state 15 `LMSevaluationStarted`: auditors are scoring the clients' submitted local models. The round hasn't ended. *(Real output from a DevNet 2.0-candidate test deployment on OP Sepolia, 16 Dec 2026. The subgraph was hours behind, so din-agent skipped it and read the chain through `dincli`.)*
>
> **You:** How many auditors are evaluating it?
> **Assistant:** *(calls `gi_participants` ✅)* 9 auditors are registered for GI 1, in 3 batches of 3, and they're evaluating 9 local models submitted by clients. Scoring is commit-reveal: 3 auditors had committed scores and none had revealed yet. *(Real output, same deployment; the subgraph data was several hours old.)*
>
> **You:** Which models are registered?
> **Assistant:** *(calls `list_models` ✅)* …
>
> **You:** My local-model submission failed. Why?
> **Assistant:** *(calls `explain_tx` 🔜)* It reverted because the submission window isn't open yet. The model owner has to start it first.

## Tools

| Tool | What it does | Data source | Status |
|---|---|---|---|
| `gi_state` | State of a model's training round (global iteration, GI): its phase and whether it has ended | Subgraph, falling back to `dincli task gi show-state` | ✅ subgraph; ✅ `dincli` fallback (DevNet PR #418 merged) |
| `gi_participants` | Who's in a round: registered aggregators and auditors, auditor batches, how many auditors have committed and revealed scores (commit-reveal), and the clients' local models with their evaluation results | Subgraph, falling back to 4 `dincli model-owner … show` commands (read-only, so they work for anyone, not just the model owner) | ✅ both paths (`dincli` with PR #418 and commit/reveal counts with PR #422, both merged) |
| `list_models` | Registered models, newest first, with each one's latest round | Subgraph | ✅ |
| `my_status` | A wallet's model/GI roles, local-model submissions, audit score commits/reveals, and T1/T2 aggregation commits/reveals | Subgraph | 🟡 implemented; assigned batches require the pending DevNet subgraph update |
| `din_contracts` | DIN platform contract addresses | `dincli system din-info` | ✅ (DevNet PR #418 merged) |
| `dincli_version` | Installed `dincli` version | `dincli version` | ✅ |

Status key: ✅ tested live against the DevNet 2.0 candidate on OP Sepolia (16 Dec 2026); 🟡 implemented, but not live-tested until its upstream schema change is deployed

`my_status` uses the address fields already indexed by the subgraph for model owner/client and GI registrations, plus score/aggregation commit-reveal records. The current DevNet subgraph does not index who was assigned to auditor, T1, or T2 batches; until [InfiniteZeroFoundation/DevNet#453](https://github.com/InfiniteZeroFoundation/DevNet/pull/453) is merged and deployed (tracked by [InfiniteZeroFoundation/DevNet#452](https://github.com/InfiniteZeroFoundation/DevNet/issues/452)), `my_status` explicitly reports batch assignments as unavailable rather than inferring them from registrations.

### Where the data comes from

1. **The subgraph first**, when `DIN_SUBGRAPH_URL` is set. It needs no wallet, it's fast, and it has the history.
2. **`dincli` as the fallback**, when there's no subgraph, it's down, or it hasn't indexed the data yet.
3. **`dincli` only for actions** (planned). The user's own wallet signs in `dincli`.

Every answer says which source it came from. A subgraph answer also says which block it's indexed up to and how old that block is.

**Stale subgraphs are skipped.** A subgraph can fall behind while still reporting itself "synced". On 16 Dec 2026 a local graph-node hit RPC rate limits (HTTP 429) and stalled about 9 hours behind. So din-agent checks the indexed block twice: its timestamp against the clock (`DIN_SUBGRAPH_MAX_LAG_S`, default 10 minutes), and its number against the chain head from an RPC node (`DIN_SUBGRAPH_MAX_LAG_BLOCKS`, default 300 blocks), so the lag is measured without trusting the indexer. If either is exceeded, tools fall back to `dincli`, and subgraph-only tools return an error instead of old data.

**Mixed deployments are refused.** The subgraph and `dincli` can read different DIN deployments on the same chain. On 16 Dec 2026 `dincli` read DevNet 1.0 while the subgraph read the 2.0 candidate, and the answers disagreed with no warning. Now, on its first subgraph read, din-agent compares `dincli`'s Coordinator address (from `system din-info`) with the contracts the subgraph indexes. If they differ, it doesn't use the subgraph, and the answer says why. This takes one `dincli` call (a few seconds) per server session. When `dincli` isn't available there's no second source to conflict with, so the subgraph is used as before.

**Upstream fixes:** older `dincli` builds ask for a wallet password even for read-only commands, which broke the `dincli` fallback from an MCP server. That was fixed in [DevNet #417](https://github.com/InfiniteZeroFoundation/DevNet/issues/417) / [PR #418](https://github.com/InfiniteZeroFoundation/DevNet/pull/418) (merged 17 Dec 2026), and per-model commit/reveal counts in `lms-evaluation show` were added in [DevNet #421](https://github.com/InfiniteZeroFoundation/DevNet/issues/421) / [PR #422](https://github.com/InfiniteZeroFoundation/DevNet/pull/422) (merged 21 Dec 2026).

## Roadmap

1. **Read** (now): round status, models, contracts.
2. **Explain:** decode why a transaction failed, and answer protocol questions from the DevNet docs (RAG).
3. **Act:** register, stake, submit a model. The assistant proposes the exact `dincli` command, you confirm it, and `dincli` signs with your wallet. din-agent never holds keys.
4. **Remote:** an HTTP transport with authentication, deployed to the cloud, so you can connect without a local install.

Remote Streamable HTTP, Docker, and Kubernetes deployment scaffolding are available; see
the [remote deployment guide](docs/remote.md). Cloud infrastructure is not provisioned by this repo.

## Setup

Requires Python 3.12+, [uv](https://docs.astral.sh/uv/) and, for the `dincli` tools, `dincli` on your `PATH`.

**Without cloning** (quickest way to run it; PyPI publish deferred):

```bash
uvx --from git+https://github.com/umermjd11/din-agent din-agent
```

**From a local clone** (for development and running the tests):

```bash
git clone https://github.com/umermjd11/din-agent && cd din-agent
uv sync
uv run pytest        # 57 tests; 5 live tests are deselected by default; one fetches DevNet's DINShared.sol
                     # to check the GI state names (set DIN_DEVNET_SHARED_SOL to a local copy)
uv run python evals/fail_closed.py   # offline 5-case fail-closed eval
uv run pytest -m live                # opt-in live smoke tests (needs DIN_SUBGRAPH_URL and/or DIN_DINCLI)
```

### Configure

| Variable | Needed for | Example |
|---|---|---|
| `DIN_SUBGRAPH_URL` | `list_models`, and the fast path of `gi_state` | `http://localhost:8000/subgraphs/name/din-protocol` (local graph-node from DevNet's `subgraph/`) |
| `DIN_SUBGRAPH_NETWORK` | Which network the subgraph indexes. When a tool call names a network, the subgraph is used only if it matches; otherwise din-agent reads through `dincli` | `sepolia_op_devnet` |
| `DIN_SUBGRAPH_MAX_LAG_S` | How old subgraph data may be before it's skipped (default `600`) | `600` |
| `DIN_SUBGRAPH_MAX_LAG_BLOCKS` | How many blocks the subgraph may trail the chain head (default `300`, about 10 minutes on OP Sepolia) | `300` |
| `DIN_RPC_URL` | RPC node for the chain-head check. If unset, din-agent uses `SEPOLIA_OP_DEVNET_RPC_URL` from the `.env` in `DIN_DINCLI_CWD`, the same RPC `dincli` uses. Without either, only the time check runs, and answers say so | `https://...` |
| `DIN_DINCLI` | Which `dincli` to run (default: the one on `PATH`) | `/path/to/dincli` or a wrapper script |
| `DIN_DINCLI_CWD` | Folder to run `dincli` in. `dincli` reads RPC URLs from `./.env`, so use the folder holding yours | `/path/to/your/din-state` |

There's no default URL on purpose. A subgraph indexes a single deployment, so it has to match the network you use, and so does `dincli`. `dincli` takes contract addresses from its bundled `config/din_info.json`, so a `dincli` built for another deployment (for example DevNet 1.0 vs a 2.0 test deployment on the same chain) reads different contracts. din-agent detects that and refuses to mix the two (see above), but check that `din_contracts` shows the addresses you expect. Use the query path **without** `/graphql`: graph-node answers query POSTs at `/subgraphs/name/<name>`, and `.../graphql` is only the browser playground.

### Connect to an MCP client

**Claude Code.** Run this once, in any terminal and from any folder. `--scope user` makes din-agent available in every Claude Code session, wherever you start it. Without it, the server is registered only for the folder you ran the command in.

```bash
claude mcp add din-agent --scope user \
  --env DIN_SUBGRAPH_URL=http://localhost:8000/subgraphs/name/din-protocol \
  --env DIN_SUBGRAPH_NETWORK=sepolia_op_devnet \
  --env DIN_DINCLI_CWD=/path/to/your/din-state \
  -- uvx --from git+https://github.com/umermjd11/din-agent din-agent
```

If you cloned the repo locally, replace the last line with `-- uv --directory /path/to/din-agent run din-agent`.

- `DIN_SUBGRAPH_URL` is optional. Leave it out if you don't run a subgraph, and din-agent will use `dincli` only.
- `DIN_DINCLI_CWD` should be the folder holding your `dincli` `.env`, the one with your RPC URL.
- Add `--env DIN_DINCLI=/path/to/dincli` if the `dincli` you want isn't the one on your `PATH`.

Then:

1. Open a **new** Claude Code session. Sessions that are already running don't pick up new servers.
2. Type `/mcp` and check that `din-agent` is connected.
3. Ask: *"What's the state of model 0's current training round?"*

To change the settings later, run `claude mcp remove din-agent --scope user`, then add it again.

**Other clients** (Claude Desktop, VS Code, Cursor, ...): add a stdio server with the command `uvx --from git+https://github.com/umermjd11/din-agent din-agent` (or `uv --directory /path/to/din-agent run din-agent` from a local clone) and the same environment variables, in the client's MCP server settings.

## Safety

- **Read-only today.** Every tool is marked read-only for MCP clients. Everything they read is public on-chain data, so you don't need any DIN role to use them. `dincli`'s `model-owner` reads are open to anyone. Roles are enforced only on transactions, and sensitive data (such as audit test sets) is protected by encryption and commit-reveal, not by hiding reads.
- **No secrets.** din-agent never asks for or stores keys. `dincli` runs with no stdin, so it can never read the MCP message stream, for example as a password prompt.
- **Allow-list, no shell.** Only the `dincli` commands in `dincli_runner.ALLOWED` can run, and arguments are passed as a list, so tool input can't become an extra command or flag.
- **Inputs are validated** before anything runs: known networks only, non-negative IDs, bounded limits.

See [`docs/design.md`](docs/design.md) for design decisions and open questions.

## License

[MIT](LICENSE)
