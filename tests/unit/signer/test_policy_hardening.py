"""Pengetatan kebijakan dari review #133: H2, allow_swap, M1, M2, M4, dan kasus tambahan."""

import base64
import struct
import threading
from decimal import Decimal
from pathlib import Path

import pytest
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.message import MessageV0
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.transaction import VersionedTransaction

from taos.config.signer_schema import SignerConfig, SignerMintConfig
from taos.signer import programs as p
from taos.signer.ledger import SignerLedger
from taos.signer.protocol import SignContext
from tests.unit.signer import txbuild as tb
from tests.unit.signer.conftest import NOW, ServiceFactory
from tests.unit.signer.test_policy import _sign

OTHER = tb.OTHER


def _swap_tx(w: Pubkey, **kw: object) -> str:
    return tb.encode_v0(w, tb.sol_to_usdc(w, **kw))  # type: ignore[arg-type]


# --- allow_swap (keputusan koordinator) ---------------------------------------------------


def test_swap_disabled_by_default() -> None:
    assert SignerConfig().allow_swap is False


def test_swap_rejected_unless_enabled(make_service: ServiceFactory, keypair: Keypair) -> None:
    config = tb.signer_config(allow_swap=False)
    reply = _sign(make_service(config), _swap_tx(keypair.pubkey()), tb.swap_context())

    assert "swap purpose is disabled" in reply["rejected"]


def test_transfer_self_allowed_with_swap_disabled(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    tx = tb.encode_v0(w, [tb.sol_transfer(w, w, 1_000)])
    config = tb.signer_config(allow_swap=False)

    assert "signed_tx" in _sign(make_service(config), tx, tb.self_context(1_000))


# --- H2: quote acuan independen -----------------------------------------------------------


def test_reference_quote_requested_for_the_same_swap(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    quotes = tb.FakeQuotes(15_000_000)
    _sign(make_service(quotes=quotes), _swap_tx(keypair.pubkey()), tb.swap_context())

    assert quotes.calls == [(str(tb.WSOL), str(tb.USDC), 100_000_000)]


def test_min_out_below_reference_quote_rejected(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    # Klien menyatakan min_out rendah dan tx konsisten dengannya; acuan signer jauh lebih tinggi.
    quotes = tb.FakeQuotes(20_000_000)  # 1% slippage → minimal 19_800_000
    reply = _sign(make_service(quotes=quotes), _swap_tx(keypair.pubkey()), tb.swap_context())

    assert "below the signer's reference quote" in reply["rejected"]


def test_reference_quote_failure_rejects(make_service: ServiceFactory, keypair: Keypair) -> None:
    quotes = tb.FakeQuotes(fail=True)
    reply = _sign(make_service(quotes=quotes), _swap_tx(keypair.pubkey()), tb.swap_context())

    assert "reference quote unavailable" in reply["rejected"]


def test_reference_quote_fetched_outside_the_lock(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    # Review #133 LOW-2: API yang lambat tidak boleh menahan lock global signer.
    held: list[bool] = []

    class _Probe(tb.FakeQuotes):
        def reference_out(self, input_mint: str, output_mint: str, in_amount: int) -> int:
            held.append(service._lock.locked())
            return super().reference_out(input_mint, output_mint, in_amount)

    service = make_service(quotes=_Probe(15_000_000))
    reply = _sign(service, _swap_tx(keypair.pubkey()), tb.swap_context())

    assert "signed_tx" in reply
    assert held == [False]


def test_transfer_self_needs_no_quote(make_service: ServiceFactory, keypair: Keypair) -> None:
    w = keypair.pubkey()
    quotes = tb.FakeQuotes(fail=True)
    tx = tb.encode_v0(w, [tb.sol_transfer(w, w, 1_000)])

    assert "signed_tx" in _sign(make_service(quotes=quotes), tx, tb.self_context(1_000))


# --- M1: sumber transfer token, Token-2022 ---------------------------------------------------


def test_token_transfer_from_foreign_source_rejected(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    ix = tb.token_transfer(OTHER, tb.ata(w, tb.USDC), w, 5)
    tx = tb.encode_v0(w, [*tb.sol_to_usdc(w), ix])

    assert "token transfer source" in _sign(make_service(), tx, tb.swap_context())["rejected"]


def test_transfer_checked_mint_must_match(make_service: ServiceFactory, keypair: Keypair) -> None:
    w = keypair.pubkey()
    ix = Instruction(
        p.TOKEN,
        bytes([p.TOKEN_TRANSFER_CHECKED]) + struct.pack("<QB", 5, 6),
        [
            AccountMeta(tb.ata(w, tb.USDC), False, True),
            AccountMeta(tb.WSOL, False, False),
            AccountMeta(tb.ata(w, tb.WSOL), False, True),
            AccountMeta(w, True, False),
        ],
    )
    tx = tb.encode_v0(w, [*tb.sol_to_usdc(w), ix])

    assert "mint does not match" in _sign(make_service(), tx, tb.swap_context())["rejected"]


def test_token_2022_rejected_for_mints_not_marked(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    t22_ata = tb.ata(w, tb.USDC, p.TOKEN_2022)
    ix = Instruction(
        p.TOKEN_2022, bytes([p.TOKEN_SYNC_NATIVE]), [AccountMeta(t22_ata, False, True)]
    )
    tx = tb.encode_v0(w, [*tb.sol_to_usdc(w), ix])

    assert "Token-2022" in _sign(make_service(), tx, tb.swap_context())["rejected"]


def test_swap_into_token_2022_ata_of_unmarked_mint_rejected(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    ixs = tb.sol_to_usdc(w)
    ixs[6] = tb.Route(
        w, tb.WSOL, tb.USDC, 100_000_000, 15_000_000, destination=tb.ata(w, tb.USDC, p.TOKEN_2022)
    ).instruction()

    reply = _sign(make_service(), tb.encode_v0(w, ixs), tb.swap_context())

    assert "swap destination" in reply["rejected"]


def test_token_2022_allowed_for_marked_mint(make_service: ServiceFactory, keypair: Keypair) -> None:
    w = keypair.pubkey()
    mint = Pubkey.new_unique()
    mints = {
        **tb.signer_config().mints,
        "T22": SignerMintConfig(
            mint=str(mint),
            decimals=6,
            max_in_per_tx=Decimal(100),
            max_in_per_day=Decimal(100),
            token_2022=True,
        ),
    }
    config = tb.signer_config(mints=mints)
    t22_ata = tb.ata(w, mint, p.TOKEN_2022)
    route = tb.Route(
        w, tb.WSOL, mint, 100_000_000, 15_000_000, destination=t22_ata, output_program=p.TOKEN_2022
    )
    ixs = [*tb.sol_to_usdc(w)[:5], route.instruction()]
    ctx = tb.swap_context(output_mint=str(mint))

    assert "signed_tx" in _sign(make_service(config), tb.encode_v0(w, ixs), ctx)


def test_wsol_cannot_be_marked_token_2022() -> None:
    with pytest.raises(ValueError, match="wrapped SOL"):
        SignerMintConfig(
            mint=str(tb.WSOL),
            decimals=9,
            max_in_per_tx=Decimal(1),
            max_in_per_day=Decimal(1),
            token_2022=True,
        )


# --- M4: wrap hanya ke ATA Token wSOL -----------------------------------------------------


def test_wrap_into_token_2022_wsol_account_rejected(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    ixs = tb.sol_to_usdc(w)
    ixs[3] = tb.sol_transfer(w, tb.ata(w, tb.WSOL, p.TOKEN_2022), 100_000_000)

    reply = _sign(make_service(), tb.encode_v0(w, ixs), tb.swap_context())

    assert "wSOL account" in reply["rejected"]


# --- M2: batas fee harian (lamport) --------------------------------------------------------


def test_daily_fee_cap_counts_priority_fee_and_ata_rent(
    make_service: ServiceFactory, keypair: Keypair, db_path: Path
) -> None:
    w = keypair.pubkey()
    # 300_000 CU x 50_000 µL = 15_000 lamport + 2 ATA x 2_039_280 + 5_000 fee dasar
    expected = 15_000 + 2 * 2_039_280 + 5_000
    config = tb.signer_config(max_fee_lamports_per_day=expected * 2)
    service = make_service(config)
    tx = _swap_tx(w, in_amount=100_000)
    ctx = tb.swap_context(in_amount=100_000, min_out=1)
    quotes_ok = tb.FakeQuotes(15_000_000)
    del quotes_ok

    assert "signed_tx" in _sign(service, tx, ctx)
    assert "signed_tx" in _sign(service, tx, ctx)
    reply = _sign(service, tx, ctx)

    assert "daily fee limit" in reply["rejected"]
    ledger = SignerLedger(db_path)
    assert ledger.fee_lamports_on(NOW.date().isoformat()) == expected * 2
    ledger.close()


def test_priority_fee_without_unit_limit_assumes_the_maximum(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    config = tb.signer_config(max_fee_lamports_per_day=50_000)
    tx = tb.encode_v0(w, [tb.cu_price(100_000), tb.sol_transfer(w, w, 1_000)])

    # 1_400_000 CU x 100_000 µL = 140_000 lamport > 50_000
    assert "daily fee limit" in _sign(make_service(config), tx, tb.self_context(1_000))["rejected"]


# --- kasus tambahan -----------------------------------------------------------------------


def _token_ix(tag: int, w: Pubkey, program: Pubkey = p.TOKEN) -> Instruction:
    return Instruction(
        program,
        bytes([tag]) + bytes(9),
        [
            AccountMeta(tb.ata(w, tb.USDC), False, True),
            AccountMeta(tb.USDC, False, True),
            AccountMeta(w, True, False),
        ],
    )


@pytest.mark.parametrize(
    ("tag", "program"),
    [
        (6, p.TOKEN),  # SetAuthority
        (8, p.TOKEN),  # Burn
        (7, p.TOKEN),  # MintTo
        (4, p.TOKEN),  # Approve
        (26, p.TOKEN_2022),  # TransferFeeExtension
        (36, p.TOKEN_2022),  # TransferHookExtension
        (35, p.TOKEN_2022),  # PermanentDelegate init
    ],
)
def test_other_token_instructions_rejected(
    make_service: ServiceFactory, keypair: Keypair, tag: int, program: Pubkey
) -> None:
    w = keypair.pubkey()
    tx = tb.encode_v0(w, [*tb.sol_to_usdc(w), _token_ix(tag, w, program)])

    assert set(_sign(make_service(), tx, tb.swap_context())) == {"rejected"}


@pytest.mark.parametrize("tag", [0, 1, 3, 4, 8, 9, 11])
def test_non_transfer_system_instructions_rejected(
    make_service: ServiceFactory, keypair: Keypair, tag: int
) -> None:
    w = keypair.pubkey()
    ix = Instruction(
        p.SYSTEM,
        struct.pack("<I", tag) + bytes(8),
        [AccountMeta(w, True, True), AccountMeta(w, False, True)],
    )
    tx = tb.encode_v0(w, [ix])

    assert "only transfer" in _sign(make_service(), tx, tb.self_context())["rejected"]


@pytest.mark.parametrize(
    "data", [bytes([1]) + struct.pack("<I", 256 * 1024), bytes([4]) + struct.pack("<I", 1 << 20)]
)
def test_other_compute_budget_instructions_rejected(
    make_service: ServiceFactory, keypair: Keypair, data: bytes
) -> None:
    w = keypair.pubkey()
    tx = tb.encode_v0(w, [Instruction(p.COMPUTE_BUDGET, data, []), tb.sol_transfer(w, w, 1)])

    assert "compute budget" in _sign(make_service(), tx, tb.self_context(1))["rejected"]


def test_compute_unit_limit_cap(make_service: ServiceFactory, keypair: Keypair) -> None:
    w = keypair.pubkey()
    config = tb.signer_config(max_compute_unit_limit=200_000)
    tx = tb.encode_v0(w, [tb.cu_limit(200_001), tb.sol_transfer(w, w, 1)])

    assert "compute unit limit" in _sign(make_service(config), tx, tb.self_context(1))["rejected"]


def test_close_of_foreign_token_account_rejected(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    tx = tb.encode_v0(w, [*tb.sol_to_usdc(w), tb.close_account(OTHER, w, w)])

    assert "foreign token account" in _sign(make_service(), tx, tb.swap_context())["rejected"]


def _with_header(tx_b64: str, readonly_signed: int | None = None, dup: bool = False) -> str:
    tx = VersionedTransaction.from_bytes(base64.b64decode(tx_b64))
    raw = bytearray(bytes(tx.message))
    # bytes(MessageV0) tanpa prefiks versi: header 3 byte, compact-u16 jumlah kunci, lalu kunci.
    if readonly_signed is not None:
        raw[1] = readonly_signed
    if dup:
        first = raw[4:36]
        raw[36:68] = first  # kunci statis kedua = kunci pertama (wallet)
    message = MessageV0.from_bytes(bytes(raw))
    out = VersionedTransaction.populate(message, [Signature.default()])
    return base64.b64encode(bytes(out)).decode()


def test_readonly_fee_payer_rejected(make_service: ServiceFactory, keypair: Keypair) -> None:
    w = keypair.pubkey()
    tx = _with_header(tb.encode_v0(w, [tb.sol_transfer(w, w, 1)]), readonly_signed=1)

    assert set(_sign(make_service(), tx, tb.self_context(1))) == {"rejected"}


def test_duplicate_static_keys_rejected(make_service: ServiceFactory, keypair: Keypair) -> None:
    w = keypair.pubkey()
    tx = _with_header(tb.encode_v0(w, [tb.sol_transfer(w, OTHER, 1)]), dup=True)

    assert "duplicate account" in _sign(make_service(), tx, tb.self_context(1))["rejected"]


def test_legacy_message_out_of_policy_rejected(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    tx = tb.encode_legacy(w, [*tb.sol_to_usdc(w), tb.close_account(tb.ata(w, tb.USDC), OTHER, w)])

    assert "rent goes elsewhere" in _sign(make_service(), tx, tb.swap_context())["rejected"]


def test_legacy_transfer_self_accepted(make_service: ServiceFactory, keypair: Keypair) -> None:
    w = keypair.pubkey()
    tx = tb.encode_legacy(w, [tb.sol_transfer(w, w, 1_000)])

    assert "signed_tx" in _sign(make_service(), tx, tb.self_context(1_000))


def test_concurrent_requests_cannot_exceed_daily_limit(
    make_service: ServiceFactory, keypair: Keypair, db_path: Path
) -> None:
    w = keypair.pubkey()
    service = make_service()
    tx = _swap_tx(w, in_amount=300_000_000)
    ctx = tb.swap_context(in_amount=300_000_000, min_out=1)
    replies: list[dict[str, str]] = []
    threads = [
        threading.Thread(target=lambda: replies.append(_sign(service, tx, ctx))) for _ in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum("signed_tx" in r for r in replies) == 3  # 3 x 0.3 <= 1 SOL/hari
    ledger = SignerLedger(db_path)
    assert ledger.signed_on(str(tb.WSOL), NOW.date().isoformat()) == Decimal("0.9")
    ledger.close()


def test_signcontext_roundtrip() -> None:
    ctx = SignContext("swap", str(tb.WSOL), str(tb.USDC), 1, 2)

    assert ctx.to_json()["in_amount"] == "1"


def test_transfer_checked_declared_mint_must_be_the_accounts_mint(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    usdc = tb.ata(w, tb.USDC)
    ix = Instruction(
        p.TOKEN,
        bytes([p.TOKEN_TRANSFER_CHECKED]) + struct.pack("<QB", 5, 9),
        [
            AccountMeta(usdc, False, True),
            AccountMeta(tb.WSOL, False, False),
            AccountMeta(usdc, False, True),
            AccountMeta(w, True, False),
        ],
    )
    tx = tb.encode_v0(w, [*tb.sol_to_usdc(w), ix])

    assert (
        "mint does not match the source" in _sign(make_service(), tx, tb.swap_context())["rejected"]
    )
