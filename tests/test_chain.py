import httpx
import pytest

from din_agent import chain, subgraph
from din_agent.chain import ChainUnavailable
from din_agent.subgraph import SubgraphUnavailable

from test_subgraph import meta

SECRET_URL = "https://rpc.example/v2/SECRET-KEY"


def test_rpc_url_from_env(monkeypatch):
    monkeypatch.setenv("DIN_RPC_URL", SECRET_URL)
    assert chain.rpc_url() == SECRET_URL


def test_rpc_url_from_dincli_env_file_last_wins(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text("# comment\nSEPOLIA_OP_DEVNET_RPC_URL=https://old\n"
                                   "SEPOLIA_OP_DEVNET_RPC_URL='https://new/key'\nOTHER=x\n")
    monkeypatch.setenv("DIN_DINCLI_CWD", str(tmp_path))
    assert chain.rpc_url() == "https://new/key"


def test_no_rpc_configured():
    assert chain.rpc_url() is None
    with pytest.raises(ChainUnavailable, match="no RPC URL"):
        chain.head_block()


def test_head_block_parses_hex(monkeypatch):
    monkeypatch.setenv("DIN_RPC_URL", SECRET_URL)
    sent = []

    def post(url, json, timeout):
        sent.append(json)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0x3239a1e"},
                              request=httpx.Request("POST", url))

    monkeypatch.setattr(chain.httpx, "post", post)
    assert chain.head_block() == 0x3239A1E
    assert sent[0]["method"] == "eth_blockNumber"


def test_rpc_error_never_shows_the_url(monkeypatch):
    monkeypatch.setenv("DIN_RPC_URL", SECRET_URL)

    def post(url, json, timeout):
        raise httpx.ConnectError(f"cannot reach {url}")

    monkeypatch.setattr(chain.httpx, "post", post)
    with pytest.raises(ChainUnavailable) as e:
        chain.head_block()
    assert "SECRET" not in str(e.value) and e.value.__cause__ is None


def fresh_data(number):
    return {"_meta": meta(age_s=5, number=number)}


def test_close_to_chain_head_is_fresh(monkeypatch):
    monkeypatch.setattr(chain, "head_block", lambda: 1100)
    assert subgraph.check_fresh(fresh_data(1000)) == "indexed up to block 1000, chain head 1100 (100 blocks behind)"


def test_far_behind_chain_head_is_stale_even_if_its_clock_looks_fine(monkeypatch):
    monkeypatch.setattr(chain, "head_block", lambda: 20000)
    with pytest.raises(SubgraphUnavailable, match="19000 blocks behind the chain head 20000"):
        subgraph.check_fresh(fresh_data(1000))


def test_no_rpc_falls_back_to_the_time_check_and_says_so():
    assert "chain head not checked: no RPC URL" in subgraph.check_fresh(fresh_data(1000))
