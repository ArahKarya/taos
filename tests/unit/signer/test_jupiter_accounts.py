"""Aturan akun route Jupiter atas daftar akun yang sudah di-resolve (review #133 MEDIUM-1, C2,
LOW-1) dan transaksi Jupiter nyata dengan ALT hasil rekaman RPC mainnet."""

import base64
import dataclasses
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from solders.address_lookup_table_account import AddressLookupTableAccount
from solders.instruction import AccountMeta, CompiledInstruction, Instruction
from solders.keypair import Keypair
from solders.pubkey import Pubkey

from taos.config.signer_schema import SignerConfig, SignerMintConfig
from taos.signer import alt, jupiter
from taos.signer import programs as p
from taos.signer.policy import evaluate
from taos.signer.protocol import SignContext
from taos.signer.txview import PolicyViolation, TxView, decode_transaction
from tests.unit.signer import txbuild as tb
from tests.unit.signer.conftest import ServiceFactory
from tests.unit.signer.test_policy import _sign

FIXTURES = Path(__file__).parents[2] / "fixtures"
ROUTES = json.loads((FIXTURES / "jupiter_swaps.json").read_text())["swaps"]
RECORDED = json.loads((FIXTURES / "jupiter_alts.json").read_text())["tables"]
BONK = Pubkey.new_unique()
OTHER = Pubkey.new_unique()
TABLE = Pubkey.new_unique()
K = tb.POOL_KEYS


class _Usage:
    def signed_amount(self, mint: str) -> Decimal:
        return Decimal(0)

    def fee_lamports(self) -> int:
        return 0


def _swap_tx(wallet: Pubkey, route: tb.Route, table: list[Pubkey]) -> str:
    ixs = tb.sol_to_usdc(wallet)
    ixs[6] = route.instruction()
    return tb.encode_v0(wallet, ixs, [AddressLookupTableAccount(TABLE, table)])


def _shared(wallet: Pubkey, **kw: object) -> tb.Route:
    return tb.Route(wallet, tb.WSOL, tb.USDC, 100_000_000, 15_000_000, **kw)  # type: ignore[arg-type]


def _signed(make_service: ServiceFactory, tx: str, table: list[Pubkey], **kw: object) -> str:
    service = make_service(tables=tb.FakeTables([AddressLookupTableAccount(TABLE, table)]), **kw)
    reply = _sign(service, tx, tb.swap_context())
    return reply.get("rejected", "signed")


# --- MEDIUM-1: akun dari ALT ikut diperiksa ---------------------------------------------------


def test_leg_accounts_from_lookup_table_accepted(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    table = [*K[:7], p.WHIRLPOOL, tb.USDC]

    assert _signed(make_service, _swap_tx(w, _shared(w), table), table) == "signed"


def test_hidden_foreign_wallet_ata_in_lookup_table_rejected(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    # Dulu akun dari ALT dilewati pemeriksaan (MEDIUM-1): ATA BONK wallet disembunyikan di sana.
    w = keypair.pubkey()
    route = _shared(w, pool_accounts=(BONK, tb.ata(w, BONK)))
    table = [*K[:7], p.WHIRLPOOL, BONK, tb.ata(w, BONK)]

    reason = _signed(make_service, _swap_tx(w, route, table), table)

    assert "another token account of the wallet" in reason


@pytest.mark.parametrize("program", [p.TOKEN, p.TOKEN_2022])
def test_hidden_foreign_ata_at_leg_user_position_rejected(
    make_service: ServiceFactory, keypair: Keypair, program: Pubkey
) -> None:
    # Mint BONK tidak muncul sama sekali: hanya pin posisi akun token user leg yang menangkapnya.
    w = keypair.pubkey()
    foreign = tb.ata(w, BONK, program)
    leg = tb.whirlpool_leg(w, foreign, tb.ata(w, tb.USDC))
    ix = tb.plain_route(
        w, tb.WSOL, tb.USDC, (100_000_000, 15_000_000), tb.plan(tb.WHIRLPOOL_STEP), leg
    )
    table = [*K[:7], p.WHIRLPOOL, tb.USDC, foreign]
    tx = tb.encode_v0(w, [*tb.sol_to_usdc(w)[:6], ix], [AddressLookupTableAccount(TABLE, table)])

    reason = _signed(make_service, tx, table)

    assert "moves tokens between unexpected accounts" in reason


def test_route_variant_with_wallet_authority_leg_accepted(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    leg = tb.dlmm_leg(w, tb.ata(w, tb.USDC), tb.ata(w, tb.WSOL))
    ix = tb.plain_route(w, tb.USDC, tb.WSOL, (5_000_000, 40_000), tb.plan(tb.DLMM_STEP), leg)
    table = [*K[7:13], p.METEORA_DLMM, tb.WSOL]
    tx = tb.encode_v0(w, [tb.cu_limit(), ix], [AddressLookupTableAccount(TABLE, table)])
    service = make_service(
        tables=tb.FakeTables([AddressLookupTableAccount(TABLE, table)]),
        quotes=tb.FakeQuotes(40_000),
    )
    ctx = tb.swap_context(5_000_000, 39_800, input_mint=str(tb.USDC), output_mint=str(tb.WSOL))

    assert "signed_tx" in _sign(service, tx, ctx)


# --- C2: wallet hanya di posisi authority ----------------------------------------------------


def test_wallet_at_non_authority_position_rejected_shared(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    route = tb.Route(w, tb.WSOL, tb.USDC, 100_000_000, 15_000_000)
    pda_src, pda_dst = route.program_atas()
    leg = list(tb.whirlpool_leg(route.program_authority, pda_src, pda_dst))
    leg[5] = w  # vault A
    table = [*K[:7], p.WHIRLPOOL]

    reason = _signed(make_service, _swap_tx(w, _shared(w, leg=tuple(leg)), table), table)

    assert "signer wallet appears at Jupiter account 18" in reason


def test_wallet_as_shared_leg_authority_rejected(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    # Di shared route authority leg wajib PDA Jupiter, bukan wallet.
    w = keypair.pubkey()
    route = _shared(w)
    leg = tb.whirlpool_leg(w, *route.program_atas())
    table = [*K[:7], p.WHIRLPOOL]

    reason = _signed(make_service, _swap_tx(w, _shared(w, leg=leg), table), table)

    assert "not an authority" in reason


def test_wallet_at_non_authority_position_rejected_route(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    leg = list(tb.dlmm_leg(w, tb.ata(w, tb.USDC), tb.ata(w, tb.WSOL)))
    leg[10] = w  # host fee, bukan `user` (offset 11)
    ix = tb.plain_route(w, tb.USDC, tb.WSOL, (5_000_000, 40_000), tb.plan(tb.DLMM_STEP), tuple(leg))
    tx = tb.encode_v0(w, [ix])
    ctx = tb.swap_context(5_000_000, 39_800, input_mint=str(tb.USDC), output_mint=str(tb.WSOL))

    reply = _sign(make_service(quotes=tb.FakeQuotes(40_000)), tx, ctx)

    assert "signer wallet appears at Jupiter account 19" in reply["rejected"]


def test_route_leg_authority_must_be_the_wallet(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    leg = tb.dlmm_leg(OTHER, tb.ata(w, tb.USDC), tb.ata(w, tb.WSOL))
    ix = tb.plain_route(w, tb.USDC, tb.WSOL, (5_000_000, 40_000), tb.plan(tb.DLMM_STEP), leg)
    ctx = tb.swap_context(5_000_000, 39_800, input_mint=str(tb.USDC), output_mint=str(tb.WSOL))

    reply = _sign(make_service(quotes=tb.FakeQuotes(40_000)), tb.encode_v0(w, [ix]), ctx)

    assert "MeteoraDlmm step authority mismatch" in reply["rejected"]


# --- B3: program AMM resmi per varian --------------------------------------------------------


@pytest.mark.parametrize("program", [OTHER, p.RAYDIUM_CLMM, p.METEORA_DLMM])
def test_amm_program_mismatch_rejected(
    make_service: ServiceFactory, keypair: Keypair, program: Pubkey
) -> None:
    w = keypair.pubkey()
    route = _shared(w)
    leg = (program, *tb.whirlpool_leg(route.program_authority, *route.program_atas())[1:])
    table = [*K[:7], program]

    reason = _signed(make_service, _swap_tx(w, _shared(w, leg=leg), table), table)

    assert "does not call the official Whirlpool program" in reason


@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        ((Pubkey.new_unique(),), "outside its route steps"),
        ((), ""),
    ],
)
def test_route_accounts_must_be_consumed_exactly(
    make_service: ServiceFactory, keypair: Keypair, extra: tuple[Pubkey, ...], reason: str
) -> None:
    w = keypair.pubkey()
    table = [*K[:7], p.WHIRLPOOL]

    result = _signed(make_service, _swap_tx(w, _shared(w, pool_accounts=extra), table), table)

    assert reason in result if reason else result == "signed"


def test_variable_leg_must_be_terminated(make_service: ServiceFactory, keypair: Keypair) -> None:
    w = keypair.pubkey()
    leg = tb.clmm_leg(w, tb.ata(w, tb.WSOL), tb.ata(w, tb.USDC))[:-1]
    ix = tb.plain_route(w, tb.WSOL, tb.USDC, (100_000_000, 15_000_000), tb.plan(tb.CLMM_STEP), leg)
    tx = tb.encode_v0(w, [*tb.sol_to_usdc(w)[:6], ix])

    reply = _sign(make_service(), tx, tb.swap_context())

    assert "RaydiumClmm step is not terminated" in reply["rejected"]


def test_truncated_leg_rejected(make_service: ServiceFactory, keypair: Keypair) -> None:
    w = keypair.pubkey()
    route = _shared(w)
    leg = tb.whirlpool_leg(route.program_authority, *route.program_atas())[:-1]
    table = [*K[:7], p.WHIRLPOOL]

    reason = _signed(make_service, _swap_tx(w, _shared(w, leg=leg), table), table)

    assert "too few accounts for its steps" in reason


# --- LOW-1: akun program shared_accounts_route ------------------------------------------------


@pytest.mark.parametrize(
    ("position", "reason"),
    [
        (1, "program authority does not match"),
        (4, "program source account"),
        (5, "program destination account"),
    ],
)
def test_shared_program_accounts_must_be_the_authority_atas(
    make_service: ServiceFactory, keypair: Keypair, position: int, reason: str
) -> None:
    w = keypair.pubkey()
    ix = _shared(w).instruction()
    metas = list(ix.accounts)
    # Authority PDA id lain (sah untuk Jupiter, tapi bukan id di data instruksi), atau akun asing.
    swap_in = p.jupiter_program_authority(4) if position == 1 else Pubkey.new_unique()
    metas[position] = AccountMeta(swap_in, False, metas[position].is_writable)
    ixs = tb.sol_to_usdc(w)
    ixs[6] = Instruction(p.JUPITER_V6, bytes(ix.data), metas)

    reply = _sign(make_service(), tb.encode_v0(w, ixs), tb.swap_context())

    assert reason in reply["rejected"]


@pytest.mark.parametrize("fixture", ROUTES, ids=[r["name"] for r in ROUTES])
def test_fixture_program_accounts_are_authority_atas(fixture: dict[str, str]) -> None:
    view = _resolved(fixture)
    ix = _jupiter_ix(view)
    route = jupiter.decode_route(bytes(ix.data))
    if not route.shared:
        pytest.skip("route variant has no program accounts")
    accounts = view.accounts(ix)
    authority = p.jupiter_program_authority(route.authority_id)
    mints = [Pubkey.from_string(fixture[m]) for m in ("input_mint", "output_mint")]
    assert accounts[1] == authority
    assert accounts[4:6] == tuple(p.ata_address(authority, m, p.TOKEN) for m in mints)


# --- transaksi Jupiter nyata + ALT rekaman ----------------------------------------------------


def _recorded_tables() -> tb.FakeTables:
    tables = [
        AddressLookupTableAccount(
            Pubkey.from_string(address),
            list(alt.parse_table(entry["owner"], base64.b64decode(entry["data"]))),
        )
        for address, entry in RECORDED.items()
    ]
    return tb.FakeTables(tables)


def _resolved(fixture: dict[str, str]) -> TxView:
    return alt.resolve_lookup_tables(decode_transaction(fixture["tx"]), _recorded_tables())


def _jupiter_ix(view: TxView) -> CompiledInstruction:
    return next(ix for ix in view.instructions if view.program_id(ix) == p.JUPITER_V6)


def _fixture_config(fixture: dict[str, str]) -> SignerConfig:
    mints = {
        name: SignerMintConfig(
            mint=fixture[name],
            decimals=0,
            max_in_per_tx=Decimal(10**20),
            max_in_per_day=Decimal(10**20),
        )
        for name in ("input_mint", "output_mint")
    }
    return tb.signer_config(mints=mints, max_compute_unit_price_micro_lamports=1_000_000)


def _context(fixture: dict[str, str]) -> SignContext:
    return SignContext(
        "swap",
        fixture["input_mint"],
        fixture["output_mint"],
        int(fixture["in_amount"]),
        int(fixture["min_out"]),
    )


def _evaluate(fixture: dict[str, str], view: TxView) -> int:
    wallet = Pubkey.from_string(fixture["wallet"])
    approval = evaluate(view, _context(fixture), wallet, _fixture_config(fixture), _Usage())
    return approval.min_out


@pytest.mark.parametrize("fixture", ROUTES, ids=[r["name"] for r in ROUTES])
def test_real_jupiter_transactions_pass_with_recorded_tables(fixture: dict[str, str]) -> None:
    assert _evaluate(fixture, _resolved(fixture)) >= int(fixture["min_out"])


@pytest.mark.parametrize("fixture", ROUTES, ids=[r["name"] for r in ROUTES])
def test_real_jupiter_steps_call_the_official_programs(fixture: dict[str, str]) -> None:
    view = _resolved(fixture)
    ix = _jupiter_ix(view)
    route = jupiter.decode_route(bytes(ix.data))
    fixed = p.SHARED_FIXED_ACCOUNTS if route.shared else p.ROUTE_FIXED_ACCOUNTS
    from taos.signer.jupiter_rules import split_legs  # noqa: PLC0415

    legs = split_legs(view.accounts(ix), fixed, route.steps)

    official = {p.WHIRLPOOL, p.RAYDIUM_CLMM, p.METEORA_DLMM}
    assert [view.accounts(ix)[leg.start] for leg in legs] == [
        jupiter.SWAP_VARIANTS[step.variant].program for step in route.steps
    ]
    assert {view.accounts(ix)[leg.start] for leg in legs} <= official


@pytest.mark.parametrize("fixture", ROUTES, ids=[r["name"] for r in ROUTES])
def test_real_jupiter_transactions_without_tables_rejected(fixture: dict[str, str]) -> None:
    with pytest.raises(PolicyViolation, match="lookup table"):
        alt.resolve_lookup_tables(decode_transaction(fixture["tx"]), tb.FakeTables())
    with pytest.raises(PolicyViolation, match="not resolved"):
        _evaluate(fixture, decode_transaction(fixture["tx"]))


def test_real_transaction_through_rpc_client_with_recorded_reply() -> None:
    fixture = ROUTES[0]

    def handle(request: httpx.Request) -> httpx.Response:
        address = json.loads(request.content)["params"][0]
        entry = RECORDED[address]
        value = {"owner": entry["owner"], "data": [entry["data"], "base64"], "executable": False}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {"value": value}})

    rpc = alt.RpcLookupTables(
        "https://rpc.test", timeout_s=2, transport=httpx.MockTransport(handle)
    )
    view = alt.resolve_lookup_tables(decode_transaction(fixture["tx"]), rpc)

    assert _evaluate(fixture, view) >= int(fixture["min_out"])


@pytest.mark.parametrize("fixture", ROUTES, ids=[r["name"] for r in ROUTES])
def test_real_transaction_with_hidden_foreign_ata_rejected(fixture: dict[str, str]) -> None:
    # Satu akun pool yang dimuat lewat ALT diganti ATA wallet untuk mint lain yang terlihat di
    # transaksi: sebelum resolusi ALT, akun ini tidak pernah diperiksa (MEDIUM-1).
    view = _resolved(fixture)
    assert view.loaded_keys is not None
    wallet = Pubkey.from_string(fixture["wallet"])
    declared = {Pubkey.from_string(fixture[m]) for m in ("input_mint", "output_mint")}
    other_mint = next(m for m in (tb.WSOL, tb.USDC, BONK) if m not in declared)
    victim = _loaded_pool_account(view)
    hidden = list(view.loaded_keys)
    hidden[victim] = p.ata_address(wallet, other_mint, p.TOKEN)
    tampered = dataclasses.replace(view, loaded_keys=tuple(hidden))
    config = _fixture_config(fixture)
    mints = {**config.mints, "X": SignerMintConfig(
        mint=str(other_mint), decimals=0, max_in_per_tx=Decimal(1), max_in_per_day=Decimal(1)
    )}  # fmt: skip

    with pytest.raises(PolicyViolation, match="another token account of the wallet"):
        evaluate(
            tampered,
            _context(fixture),
            wallet,
            config.model_copy(update={"mints": mints}),
            _Usage(),
        )


def _loaded_pool_account(view: TxView) -> int:
    """Indeks (di loaded_keys) akun Jupiter dari ALT yang bukan program/mint."""
    static = len(view.static_keys)
    used = {i - static for i in bytes(_jupiter_ix(view).accounts) if i >= static}
    assert view.loaded_keys is not None
    skip = {p.WHIRLPOOL, p.RAYDIUM_CLMM, p.METEORA_DLMM, p.TOKEN, tb.WSOL, tb.USDC}
    return next(i for i in sorted(used) if view.loaded_keys[i] not in skip)
