# din-agent design (v0, 16 Dec 2026)

## Goal

Let an AI assistant help DIN participants: check round status, explain the protocol and failed transactions, and later run workflow steps with the user's approval.

## Shape

- **MCP server first** (this repo). Any MCP client is the "agent" for now, so there's no LLM code or API key yet.
- **Python**, same as `dincli`. MCP Python SDK **2.x** (`MCPServer`; `FastMCP` was renamed in 2.0).
- Wrap the `dincli` **CLI as a subprocess**, not its internals. It's a stable surface and the same commands users run.

## Open decision: read-only access without a wallet

Found on day 1: `dincli system din-info` and `dincli task gi show-state` load the wallet and prompt for a password, although they only read the chain. An MCP server can't (and shouldn't) answer that prompt.

| Option | Work | Trade-off |
|---|---|---|
| A. Fix `dincli` upstream: skip wallet loading for read-only commands | A PR to DevNet | Best for every user; needs the DevNet team's review |
| B. din-agent reads the contracts itself with `web3.py` (RPC URL + ABIs from dincli) | Duplicates some dincli logic | No dependency on a dincli change |
| C. Read from the subgraph | Depends on the indexer being deployed | Studio publishing is still planned |

Recommendation: A, with B as the fallback.

## Later

1. Write tools (register, submit model) with explicit user confirmation and signing outside din-agent.
2. "Explain a failed tx": decode the revert reason against DevNet ABIs.
3. RAG over DevNet docs for protocol questions.
4. Cloud deploy of the server (HTTP transport).

## Decision (16 Dec 2026, Umer)

- **A:** fix `dincli` upstream so read-only commands skip loading the wallet. The DevNet session was asked to open the issue and the fixing PR. Umer reviews and merges.
- **C:** use the subgraph for reads, in priority order: subgraph first (`DIN_SUBGRAPH_URL`, no default, same rule as `dincli dinrep`), then `dincli` as the fallback. Actions go through `dincli` only. B (din-agent reading contracts with web3.py) isn't needed for now.

## Upstream fix status (16 Dec 2026)

Root cause, found by the DevNet session on develop @ d0ee459:
- `DinContext.get_en_w3_account_console()` (`dincli/cli/context.py:124`) prints `self.account.address` in its banner. That decrypts the keystore, which falls through to `getpass("Enter wallet password: ")` at `dincli/cli/signer.py:100`. Read-only commands call this helper only to get `w3` and the console.
- A second trigger: the `system` group callback (`dincli/cli/system.py:91`) calls it for every subcommand that isn't on its skip list.

Fix, built locally in worktree `~/tempdir/DIN/readonly-no-wallet`:
- a new RPC-only `get_en_w3_console()`, used by 24 read-only commands
- the `system` callback loads the wallet only for `--eth-balance` without `--address`
- 33 regression tests (27 fail on the old code); 1624 passed and 5 skipped in the full non-integration suite; ruff clean

**Not posted yet:** it's waiting for Umer's approval in the DevNet session. No duplicate issue exists (#350 covers the raw-key path).

## Live findings (16 Dec 2026)

- **PR #418 works from din-agent:** with that branch's `dincli` and the test-run config, `din_contracts` and `gi_state` run with no wallet and stdin closed.
- **A stale subgraph looks "synced":** the local graph-node was rate-limited by its RPC provider (HTTP 429) and stalled about 17,500 blocks (about 9.7 h) behind. It still reported `synced: true, healthy`, because its view of the chain head was stale too. din-agent reported GI 1 when the chain was at GI 2. Fix: read `_meta.block.timestamp`, and treat data older than `DIN_SUBGRAPH_MAX_LAG_S` (default 600 s) as unavailable, so `gi_state` falls back to `dincli`. Regression test: `test_stale_subgraph_falls_back_to_dincli`.
- The same risk applies to `dincli dinrep`'s subgraph path, which has no freshness check. Worth an upstream issue.
- **Correction, same day:** the "GI 2, DINaggregatorsRegistrationStarted" answer above came from **DevNet 1.0**, not the test deployment. The PR #418 worktree's `dincli` bundles DevNet 1.0 addresses in `dincli/config/din_info.json` (coordinator `0xC5B5…`). The test run's own copy has the 2.0-candidate addresses (`0x9A3e…`), and so does the subgraph. Correct state: **GI 1, state 15 LMSevaluationStarted** (task coordinator `0x1135…5039`). Lesson: both sources must index the **same deployment**, and the chain alone doesn't tell you which one. **Fixed the same day** (`deployment.py`): on its first subgraph read, din-agent compares `dincli`'s Coordinator with the subgraph's indexed contracts (`slasherRegistrations.sourceContract`). On a mismatch it skips the subgraph and says why. Checked live: the 1.0 `dincli` against the 2.0 subgraph is refused, and the test run's `dincli` matches.
