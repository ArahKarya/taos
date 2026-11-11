"""Review ulang #133: parse yang tidak boleh mematikan thread (L4), pra-cek sebelum jaringan dan
batas konkurensi (L5), klien HTTP tanpa env dan URL tepercaya (L6)."""

import json
from pathlib import Path

import httpx
import pytest
from solders.keypair import Keypair

from taos.config.signer_schema import SignerConfig
from taos.signer import alt, httpbound
from taos.signer.ledger import SignerLedger
from taos.signer.protocol import MAX_REQUEST_BYTES
from taos.signer.quotes import JupiterReferenceQuotes, ReferenceQuoteError
from tests.unit.signer import txbuild as tb
from tests.unit.signer.conftest import ServiceFactory
from tests.unit.signer.test_policy import _sign

# 20 000 tingkat (40 KB) muat di batas jawaban dan membuat json.loads melempar RecursionError.
NESTED = b"[" * 20_000 + b"]" * 20_000


# --- L4 ------------------------------------------------------------------------------------


def test_deeply_nested_request_is_rejected_and_recorded(
    make_service: ServiceFactory, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Di 8 KB CPython 3.12 belum melempar RecursionError, tapi batas rekursi (mis. thread dengan
    # stack kecil) bisa lebih rendah: parse yang gagal dengan cara apa pun = tolak + dicatat.
    line = b'{"op":"sign","tx":' + b"[" * 3000 + b"]" * 3000 + b"}\n"
    assert len(line) <= MAX_REQUEST_BYTES

    def deep(text: str) -> object:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr("taos.signer.protocol.json.loads", deep)
    reply = make_service().handle_line(line)

    assert reply == {"rejected": "request is not valid JSON"}
    ledger = SignerLedger(db_path)
    rows = ledger.rows()
    ledger.close()
    assert [r["decision"] for r in rows] == ["rejected"]


def test_unexpected_error_is_recorded(
    make_service: ServiceFactory, keypair: Keypair, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: object, **kwargs: object) -> object:
        raise RecursionError

    monkeypatch.setattr("taos.signer.service.decode_transaction", boom)
    tx = tb.encode_v0(keypair.pubkey(), tb.sol_to_usdc(keypair.pubkey()))

    reply = _sign(make_service(), tx, tb.swap_context())

    assert reply == {"rejected": "internal signer error; see the signer log"}
    ledger = SignerLedger(db_path)
    rows = ledger.rows()
    ledger.close()
    assert [(r["decision"], r["reason"]) for r in rows] == [
        ("rejected", "internal signer error; see the signer log")
    ]


def test_deeply_nested_quote_reply_fails_closed() -> None:
    transport = httpx.MockTransport(lambda r: httpx.Response(200, content=NESTED))
    quotes = JupiterReferenceQuotes("https://q.test", timeout_s=1, transport=transport)

    with pytest.raises(ReferenceQuoteError, match="unreadable"):
        quotes.reference_out(str(tb.WSOL), str(tb.USDC), 1)


def test_deeply_nested_rpc_reply_fails_closed() -> None:
    transport = httpx.MockTransport(lambda r: httpx.Response(200, content=NESTED))
    tables = alt.RpcLookupTables("https://rpc.test", timeout_s=1, transport=transport)

    with pytest.raises(alt.LookupTableError, match="unreadable"):
        tables.fetch([tb.OTHER])


# --- L5 ------------------------------------------------------------------------------------


def test_no_network_for_swap_without_a_jupiter_route(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    quotes, tables = tb.FakeQuotes(), tb.FakeTables()
    tx = tb.encode_v0(w, tb.sol_to_usdc(w)[:6])

    reply = _sign(make_service(quotes=quotes, tables=tables), tx, tb.swap_context())

    assert "exactly one Jupiter route" in reply["rejected"]
    assert quotes.calls == []
    assert tables.calls == []


def test_no_network_for_undecodable_route_or_foreign_fee_payer(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    quotes = tb.FakeQuotes()
    service = make_service(quotes=quotes)
    bad_route = tb.Route(w, tb.WSOL, tb.USDC, 100_000_000, 15_000_000, trailing=b"x")
    ixs = tb.sol_to_usdc(w)
    ixs[6] = bad_route.instruction()

    assert "trailing" in _sign(service, tb.encode_v0(w, ixs), tb.swap_context())["rejected"]
    other = tb.new_wallet().pubkey()
    reply = _sign(service, tb.encode_v0(other, tb.sol_to_usdc(other)), tb.swap_context())
    assert "fee payer" in reply["rejected"]
    assert quotes.calls == []


def test_concurrent_network_checks_are_capped(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    service = make_service()
    tx = tb.encode_v0(keypair.pubkey(), tb.sol_to_usdc(keypair.pubkey()))
    held = [service._network.acquire(blocking=False) for _ in range(8)]

    reply = _sign(service, tx, tb.swap_context())

    for ok in held:
        if ok:
            service._network.release()
    assert "busy" in reply["rejected"]
    assert "signed_tx" in _sign(service, tx, tb.swap_context())


# --- L6 ------------------------------------------------------------------------------------


@pytest.mark.parametrize("field", ["rpc_url", "quote_url"])
@pytest.mark.parametrize(
    "url",
    [
        "https://user:secret@rpc.example.com",
        "https://token@rpc.example.com/",
    ],
)
def test_urls_with_credentials_rejected(field: str, url: str) -> None:
    with pytest.raises(ValueError, match="credentials"):
        SignerConfig.model_validate({field: url})


@pytest.mark.parametrize(
    "url",
    [
        "https://localhost:8899",
        "https://127.0.0.1:8899",
        "https://10.0.0.5",
        "https://192.168.1.2/rpc",
        "https://[::1]:8899",
        "https://169.254.169.254",
        "https://rpc.localhost",
    ],
)
def test_private_rpc_needs_explicit_flag(url: str) -> None:
    with pytest.raises(ValueError, match="allow_private_endpoints"):
        SignerConfig(rpc_url=url)
    assert SignerConfig(rpc_url=url, allow_private_endpoints=True).rpc_url == url


def test_public_rpc_allowed() -> None:
    assert SignerConfig(rpc_url="https://mainnet.helius-rpc.com/?k=1").rpc_url


def test_http_clients_ignore_proxy_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:1")
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, content=json.dumps({"result": {"value": None}}).encode())

    quotes = JupiterReferenceQuotes("https://q.test", timeout_s=1)
    tables = alt.RpcLookupTables("https://rpc.test", timeout_s=1)
    assert quotes._client.trust_env is False
    assert tables._client.trust_env is False
    assert httpbound.make_client(1, httpx.MockTransport(handle)).trust_env is False
