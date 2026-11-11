"""Resolusi address lookup table di signer (review #133 MEDIUM-1): parse, RPC, fail-closed."""

import base64
import json
from collections.abc import Callable

import httpx
import pytest
from solders.address_lookup_table_account import AddressLookupTableAccount
from solders.keypair import Keypair
from solders.pubkey import Pubkey

from taos.config.signer_schema import DEFAULT_RPC_URL, SignerConfig
from taos.signer import alt
from taos.signer import programs as p
from taos.signer.txview import PolicyViolation, decode_transaction
from tests.unit.signer import txbuild as tb
from tests.unit.signer.conftest import ServiceFactory
from tests.unit.signer.test_policy import _sign

RPC = "https://rpc.test"
TABLE = Pubkey.new_unique()
ADDRESSES = tuple(Pubkey.new_unique() for _ in range(3))
Handler = Callable[[httpx.Request], httpx.Response]


def _rpc_reply(data: bytes, owner: Pubkey = p.ADDRESS_LOOKUP_TABLE) -> dict[str, object]:
    value = {"owner": str(owner), "data": [base64.b64encode(data).decode(), "base64"]}
    return {"jsonrpc": "2.0", "id": 1, "result": {"context": {"slot": 1}, "value": value}}


def _tables(handler: Handler) -> alt.RpcLookupTables:
    return alt.RpcLookupTables(RPC, timeout_s=1, transport=httpx.MockTransport(handler))


def _json(body: object, status: int = 200) -> Handler:
    return lambda request: httpx.Response(status, content=json.dumps(body).encode())


# --- parse ---------------------------------------------------------------------------------


def test_parses_active_table() -> None:
    data = tb.alt_account_data(ADDRESSES, authority=Pubkey.new_unique())

    assert alt.parse_table(str(p.ADDRESS_LOOKUP_TABLE), data) == ADDRESSES


@pytest.mark.parametrize(
    ("owner", "data", "reason"),
    [
        (str(p.TOKEN), tb.alt_account_data(ADDRESSES), "not owned"),
        (str(p.ADDRESS_LOOKUP_TABLE), tb.alt_account_data(ADDRESSES, deactivation=5), "deactiv"),
        (str(p.ADDRESS_LOOKUP_TABLE), tb.alt_account_data(ADDRESSES, kind=0), "malformed"),
        (str(p.ADDRESS_LOOKUP_TABLE), tb.alt_account_data(ADDRESSES)[:-1], "malformed"),
        (str(p.ADDRESS_LOOKUP_TABLE), bytes(40), "malformed"),
        (
            str(p.ADDRESS_LOOKUP_TABLE),
            tb.alt_account_data([Pubkey.new_unique()] * 257),
            "malformed",
        ),
    ],
)
def test_invalid_table_rejected(owner: str, data: bytes, reason: str) -> None:
    with pytest.raises(alt.LookupTableError, match=reason):
        alt.parse_table(owner, data)


def test_bad_authority_option_tag_rejected() -> None:
    data = bytearray(tb.alt_account_data(ADDRESSES))
    data[21] = 2

    with pytest.raises(alt.LookupTableError, match="malformed"):
        alt.parse_table(str(p.ADDRESS_LOOKUP_TABLE), bytes(data))


# --- RPC -----------------------------------------------------------------------------------


def test_rpc_fetches_finalized_base64_account() -> None:
    seen: list[dict[str, object]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=_rpc_reply(tb.alt_account_data(ADDRESSES)))

    found = _tables(handle).fetch([TABLE])

    assert found == {TABLE: ADDRESSES}
    assert seen[0]["method"] == "getAccountInfo"
    assert seen[0]["params"] == [str(TABLE), {"encoding": "base64", "commitment": "finalized"}]


@pytest.mark.parametrize(
    ("handler", "reason"),
    [
        (_json(_rpc_reply(tb.alt_account_data(ADDRESSES)), 500), "HTTP 500"),
        (_json({"jsonrpc": "2.0", "id": 1, "result": {"value": None}}), "not found"),
        (_json({"jsonrpc": "2.0", "id": 1, "error": {"code": -32000}}), "unreadable"),
        (_json(["x"]), "unreadable"),
        (_json({"result": {"value": {"owner": 1, "data": []}}}), "unreadable"),
        (_json({"result": {"value": {"owner": "x", "data": ["!!", "base64"]}}}), "unreadable"),
        (_json({"result": {"value": {"owner": "x", "data": ["", "base58"]}}}), "unreadable"),
        (_json(_rpc_reply(tb.alt_account_data(ADDRESSES), owner=p.TOKEN)), "not owned"),
        (_json(_rpc_reply(tb.alt_account_data(ADDRESSES, deactivation=9))), "deactivated"),
        (lambda r: httpx.Response(200, content=b"x" * (alt.MAX_RPC_BYTES + 1)), "too large"),
        (lambda r: httpx.Response(200, content=b"{not json"), "unreadable"),
    ],
)
def test_rpc_failures_fail_closed(handler: Handler, reason: str) -> None:
    with pytest.raises(alt.LookupTableError, match=reason):
        _tables(handler).fetch([TABLE])


def test_rpc_transport_error_fails_closed() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow", request=request)

    with pytest.raises(alt.LookupTableError, match="ConnectTimeout"):
        _tables(boom).fetch([TABLE])


def test_rpc_total_deadline_covers_all_tables(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter([0.0, 0.5, 5.0, 5.0, 5.0])
    monkeypatch.setattr(alt.time, "monotonic", lambda: next(clock))
    reply = _json(_rpc_reply(tb.alt_account_data(ADDRESSES)))

    with pytest.raises(alt.LookupTableError, match="deadline"):
        _tables(reply).fetch([TABLE, Pubkey.new_unique()])


def test_rpc_url_comes_from_signer_config_https_only() -> None:
    assert SignerConfig().rpc_url == DEFAULT_RPC_URL == "https://api.devnet.solana.com"
    with pytest.raises(ValueError, match="rpc_url"):
        SignerConfig(rpc_url="http://insecure.test")


# --- resolve -------------------------------------------------------------------------------


def _alt_swap(
    wallet: Pubkey, table_addresses: list[Pubkey]
) -> tuple[str, AddressLookupTableAccount]:
    table = AddressLookupTableAccount(TABLE, table_addresses)
    return tb.encode_v0(wallet, tb.sol_to_usdc(wallet), [table]), table


def test_resolves_writable_then_readonly_in_runtime_order() -> None:
    w = Pubkey.new_unique()
    tx, table = _alt_swap(w, [*tb.POOL_KEYS[:3], tb.USDC, p.WHIRLPOOL])
    view = decode_transaction(tx)

    resolved = alt.resolve_lookup_tables(view, tb.FakeTables([table]))

    lookup = view.message.address_table_lookups[0]  # type: ignore[union-attr]
    writable = [table.addresses[i] for i in bytes(lookup.writable_indexes)]
    readonly = [table.addresses[i] for i in bytes(lookup.readonly_indexes)]
    assert resolved.loaded_keys == (*writable, *readonly)
    assert len(resolved.all_keys()) == len(view.static_keys) + view.loaded_count


def test_unresolved_view_refuses_loaded_accounts() -> None:
    tx, _ = _alt_swap(Pubkey.new_unique(), [tb.POOL_KEYS[0]])
    view = decode_transaction(tx)

    with pytest.raises(PolicyViolation, match="not resolved"):
        view.all_keys()


def test_index_beyond_table_contents_rejected() -> None:
    # Tabel di RPC lebih pendek dari indeks yang dirujuk: extend setelah tanda tangan dicegah.
    tx, table = _alt_swap(Pubkey.new_unique(), [*tb.POOL_KEYS[:3]])
    short = AddressLookupTableAccount(TABLE, list(table.addresses[:1]))

    with pytest.raises(PolicyViolation, match="out of range"):
        alt.resolve_lookup_tables(decode_transaction(tx), tb.FakeTables([short]))


def test_loaded_key_duplicating_a_static_key_rejected() -> None:
    w = Pubkey.new_unique()
    tx, table = _alt_swap(w, [tb.POOL_KEYS[0]])
    clash = AddressLookupTableAccount(TABLE, [tb.ata(w, tb.WSOL)])

    with pytest.raises(PolicyViolation, match="duplicate"):
        alt.resolve_lookup_tables(decode_transaction(tx), tb.FakeTables([clash]))
    assert table


# --- lewat service -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tables",
    [
        tb.FakeTables(fail="lookup table unavailable: ConnectError"),
        tb.FakeTables(),  # tabel tidak ada
    ],
)
def test_service_rejects_when_tables_cannot_be_read(
    make_service: ServiceFactory, keypair: Keypair, tables: tb.FakeTables
) -> None:
    tx, _ = _alt_swap(keypair.pubkey(), [*tb.POOL_KEYS[:3]])

    reply = _sign(make_service(tables=tables), tx, tb.swap_context())

    assert "lookup table" in reply["rejected"]


@pytest.mark.parametrize(
    "data",
    [
        tb.alt_account_data(tb.POOL_KEYS[:3], deactivation=123),
        tb.alt_account_data(tb.POOL_KEYS[:3], kind=0),
    ],
)
def test_service_rejects_deactivated_or_invalid_table(
    make_service: ServiceFactory, keypair: Keypair, data: bytes
) -> None:
    tx, _ = _alt_swap(keypair.pubkey(), [*tb.POOL_KEYS[:3]])
    rpc = _tables(_json(_rpc_reply(data)))

    reply = _sign(make_service(tables=rpc), tx, tb.swap_context())  # type: ignore[arg-type]

    assert "lookup table" in reply["rejected"]


def test_service_rejects_foreign_owned_table(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    tx, _ = _alt_swap(keypair.pubkey(), [*tb.POOL_KEYS[:3]])
    rpc = _tables(_json(_rpc_reply(tb.alt_account_data(tb.POOL_KEYS[:3]), owner=OTHER_OWNER)))

    reply = _sign(make_service(tables=rpc), tx, tb.swap_context())  # type: ignore[arg-type]

    assert "not owned by the address lookup table program" in reply["rejected"]


def test_service_reads_tables_only_for_enabled_swaps(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    tables = tb.FakeTables()
    tx, _ = _alt_swap(keypair.pubkey(), [*tb.POOL_KEYS[:3]])

    reply = _sign(
        make_service(tb.signer_config(allow_swap=False), tables=tables), tx, tb.swap_context()
    )

    assert "swap purpose is disabled" in reply["rejected"]
    assert tables.calls == []


OTHER_OWNER = Pubkey.new_unique()
