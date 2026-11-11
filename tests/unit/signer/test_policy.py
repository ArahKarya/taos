"""Kebijakan signer: transaksi bentuk swap/transfer_self diterima, sisanya ditolak (F7-2)."""

import json
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from solders.address_lookup_table_account import AddressLookupTableAccount
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.pubkey import Pubkey

from taos.signer import programs as p
from taos.signer.ledger import SignerLedger
from taos.signer.protocol import SignContext
from taos.signer.service import SignerService
from tests.unit.signer import txbuild as tb
from tests.unit.signer.conftest import NOW, ServiceFactory


def _line(tx: str, context: SignContext) -> bytes:
    body = {"op": "sign", "tx": tx, "context": context.to_json()}
    return (json.dumps(body) + "\n").encode()


def _sign(service: SignerService, tx: str, context: SignContext) -> dict[str, str]:
    return service.handle_line(_line(tx, context))


def _swap(kp: Keypair, in_amount: int = 100_000_000) -> str:
    return tb.encode_v0(kp.pubkey(), tb.sol_to_usdc(kp.pubkey(), in_amount))


# --- diterima -----------------------------------------------------------------------------


def test_accepts_swap_shaped_transaction_and_signs_it(
    make_service: ServiceFactory, keypair: Keypair, db_path: Path
) -> None:
    reply = _sign(make_service(), _swap(keypair), tb.swap_context())

    assert set(reply) == {"signed_tx"}
    signed = tb.decode(reply["signed_tx"])
    assert signed.verify_with_results() == [True]
    assert signed.signatures[0] != tb.decode(_swap(keypair)).signatures[0]
    ledger = SignerLedger(db_path)
    rows = ledger.rows()
    ledger.close()
    assert [(r["decision"], r["in_amount"], r["purpose"]) for r in rows] == [
        ("signed", "0.100000000", "swap")
    ]
    assert rows[0]["message_hash"] is not None


def test_accepts_legacy_message(make_service: ServiceFactory, keypair: Keypair) -> None:
    tx = tb.encode_legacy(keypair.pubkey(), tb.sol_to_usdc(keypair.pubkey()))

    assert "signed_tx" in _sign(make_service(), tx, tb.swap_context())


def test_accepts_route_variant_with_program_as_empty_destination(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    wallet = keypair.pubkey()
    data = p.JUPITER_ROUTE + tb.plan(bytes([38, 100, 0, 1]))
    tail = (5_000_000).to_bytes(8, "little") + (40_000).to_bytes(8, "little") + bytes(3)
    metas = [
        AccountMeta(p.TOKEN, False, False),
        AccountMeta(wallet, True, False),
        AccountMeta(tb.ata(wallet, tb.USDC), False, True),
        AccountMeta(tb.ata(wallet, tb.WSOL), False, True),
        AccountMeta(p.JUPITER_V6, False, False),
        AccountMeta(tb.WSOL, False, False),
        AccountMeta(p.JUPITER_V6, False, False),
        AccountMeta(Pubkey.new_unique(), False, False),
        AccountMeta(p.JUPITER_V6, False, False),
        *(
            AccountMeta(a, False, True)
            for a in tb.dlmm_leg(wallet, tb.ata(wallet, tb.USDC), tb.ata(wallet, tb.WSOL))
        ),
    ]
    tx = tb.encode_v0(wallet, [Instruction(p.JUPITER_V6, data + tail, metas)])
    ctx = tb.swap_context(5_000_000, 40_000, input_mint=str(tb.USDC), output_mint=str(tb.WSOL))

    assert "signed_tx" in _sign(make_service(quotes=tb.FakeQuotes(40_000)), tx, ctx)


def test_accepts_transfer_self(make_service: ServiceFactory, keypair: Keypair) -> None:
    wallet = keypair.pubkey()
    tx = tb.encode_v0(wallet, [tb.cu_price(), tb.sol_transfer(wallet, wallet, 1_000_000)])

    assert "signed_tx" in _sign(make_service(), tx, tb.self_context(1_000_000))


def test_accepts_lookup_table_holding_only_pool_accounts(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    table = AddressLookupTableAccount(
        Pubkey.new_unique(), [*tb.POOL_KEYS[:7], p.WHIRLPOOL, tb.WSOL, tb.USDC]
    )
    tx = tb.encode_v0(keypair.pubkey(), tb.sol_to_usdc(keypair.pubkey()), [table])
    service = make_service(tables=tb.FakeTables([table]))

    assert "signed_tx" in _sign(service, tx, tb.swap_context())


def test_pubkey_op_returns_wallet(make_service: ServiceFactory, keypair: Keypair) -> None:
    assert make_service().handle_line(b'{"op":"pubkey"}\n') == {"pubkey": str(keypair.pubkey())}


# --- ditolak ------------------------------------------------------------------------------

Mutation = Callable[[Pubkey], list[Instruction]]
OTHER = Pubkey.new_unique()


def _replace(wallet: Pubkey, index: int, ix: Instruction) -> list[Instruction]:
    ixs = tb.sol_to_usdc(wallet)
    return [*ixs[:index], ix, *ixs[index + 1 :]]


REJECTIONS: dict[str, tuple[Mutation, str]] = {
    "foreign program": (
        lambda w: [*tb.sol_to_usdc(w), Instruction(OTHER, b"\x00", [AccountMeta(w, True, True)])],
        "is not allowed",
    ),
    "SOL to a foreign account": (
        lambda w: _replace(w, 3, tb.sol_transfer(w, OTHER, 100_000_000)),
        "not the wallet's own wSOL account",
    ),
    "token transfer to a foreign account": (
        lambda w: [*tb.sol_to_usdc(w), tb.token_transfer(tb.ata(w, tb.USDC), OTHER, w, 5)],
        "token transfer to a foreign account",
    ),
    "close account to another wallet": (
        lambda w: _replace(w, 7, tb.close_account(tb.ata(w, tb.WSOL), OTHER, w)),
        "rent goes elsewhere",
    ),
    "swap output to a foreign account": (
        lambda w: _replace(
            w,
            6,
            tb.Route(w, tb.WSOL, tb.USDC, 100_000_000, 15_000_000, destination=OTHER).instruction(),
        ),
        "swap destination",
    ),
    "swap of another mint than declared": (
        lambda w: _replace(
            w, 6, tb.Route(w, tb.WSOL, OTHER, 100_000_000, 15_000_000).instruction()
        ),
        "swap destination",
    ),
    "in_amount differs from declared": (
        lambda w: _replace(
            w, 6, tb.Route(w, tb.WSOL, tb.USDC, 400_000_000, 15_000_000).instruction()
        ),
        "differs from the declared in_amount",
    ),
    "min out below declared": (
        lambda w: _replace(
            w,
            6,
            tb.Route(w, tb.WSOL, tb.USDC, 100_000_000, 15_000_000, slippage_bps=1000).instruction(),
        ),
        "below the declared min_out_amount",
    ),
    "platform fee": (
        lambda w: _replace(
            w,
            6,
            tb.Route(
                w, tb.WSOL, tb.USDC, 100_000_000, 15_000_000, platform_fee_bps=20
            ).instruction(),
        ),
        "platform fee",
    ),
    "exact-out route": (
        lambda w: _replace(
            w,
            6,
            tb.Route(
                w,
                tb.WSOL,
                tb.USDC,
                100_000_000,
                15_000_000,
                discriminator=p.anchor_discriminator("shared_accounts_exact_out_route"),
            ).instruction(),
        ),
        "variant not allowed",
    ),
    "two Jupiter routes": (
        lambda w: [*tb.sol_to_usdc(w), tb.Route(w, tb.WSOL, tb.USDC, 1, 1).instruction()],
        "exactly one Jupiter route",
    ),
    "compute price over the limit": (
        lambda w: _replace(w, 1, tb.cu_price(100_001)),
        "compute unit price 100001 exceeds",
    ),
    "duplicate compute price": (
        lambda w: [tb.cu_price(), *tb.sol_to_usdc(w)],
        "duplicate compute budget",
    ),
    "ATA for another owner": (
        lambda w: _replace(w, 5, tb.create_ata(w, tb.USDC, owner=OTHER)),
        "ATA owner is not the signer wallet",
    ),
    "token approve": (
        lambda w: [
            *tb.sol_to_usdc(w),
            Instruction(
                p.TOKEN,
                bytes([4]) + bytes(8),
                [
                    AccountMeta(tb.ata(w, tb.USDC), False, True),
                    AccountMeta(OTHER, False, False),
                    AccountMeta(w, True, False),
                ],
            ),
        ],
        "token instruction not allowed",
    ),
}


@pytest.mark.parametrize("case", sorted(REJECTIONS))
def test_rejects_out_of_policy_transaction(
    case: str, make_service: ServiceFactory, keypair: Keypair, db_path: Path
) -> None:
    mutate, reason = REJECTIONS[case]
    tx = tb.encode_v0(keypair.pubkey(), mutate(keypair.pubkey()))

    reply = _sign(make_service(), tx, tb.swap_context())

    assert set(reply) == {"rejected"}
    assert reason in reply["rejected"]
    ledger = SignerLedger(db_path)
    assert [r["decision"] for r in ledger.rows()] == ["rejected"]
    ledger.close()


def test_rejects_fee_payer_other_than_wallet(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    tx = tb.encode_v0(OTHER, tb.sol_to_usdc(keypair.pubkey()))

    assert "fee payer" in _sign(make_service(), tx, tb.swap_context())["rejected"]


def test_rejects_second_required_signer(make_service: ServiceFactory, keypair: Keypair) -> None:
    extra = Instruction(p.SYSTEM, bytes(12), [AccountMeta(OTHER, True, True)])
    wallet = keypair.pubkey()
    tx = tb.encode_v0(wallet, [*tb.sol_to_usdc(wallet), extra])

    assert "exactly one signature" in _sign(make_service(), tx, tb.swap_context())["rejected"]


def test_rejects_mint_not_in_allowlist(make_service: ServiceFactory, keypair: Keypair) -> None:
    ctx = tb.swap_context(output_mint=str(OTHER))

    reply = _sign(make_service(), _swap(keypair), ctx)

    assert reply == {"rejected": "output_mint is not an allowed mint"}


def test_rejects_destination_loaded_from_lookup_table(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    wallet = keypair.pubkey()
    table = AddressLookupTableAccount(Pubkey.new_unique(), [tb.ata(wallet, tb.USDC)])
    route = tb.Route(wallet, tb.WSOL, tb.USDC, 100_000_000, 15_000_000).instruction()
    tx = tb.encode_v0(wallet, [route], [table])

    reply = _sign(make_service(tables=tb.FakeTables([table])), tx, tb.swap_context())

    assert "loaded from a lookup table" in reply["rejected"]


def test_rejects_transfer_self_to_someone_else(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    tx = tb.encode_v0(keypair.pubkey(), [tb.sol_transfer(keypair.pubkey(), OTHER, 1_000_000)])

    reply = _sign(make_service(), tx, tb.self_context(1_000_000))

    assert "not the signer wallet" in reply["rejected"]


def test_rejects_transfer_self_amount_mismatch(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    tx = tb.encode_v0(w, [tb.sol_transfer(w, w, 2_000_000)])

    assert "differ from the declared" in _sign(make_service(), tx, tb.self_context())["rejected"]


def test_rejects_swap_inside_transfer_self(make_service: ServiceFactory, keypair: Keypair) -> None:
    assert (
        "not allowed in transfer_self"
        in _sign(make_service(), _swap(keypair), tb.self_context())["rejected"]
    )


@pytest.mark.parametrize(
    "payload",
    ["not base64!!", "AAAA", "", "QUJD" * 600],
)
def test_rejects_undecodable_payload(make_service: ServiceFactory, payload: str) -> None:
    reply = make_service().handle_line(
        (
            json.dumps({"op": "sign", "tx": payload, "context": tb.swap_context().to_json()}) + "\n"
        ).encode()
    )

    assert set(reply) == {"rejected"}


def test_rejects_oversize_request(make_service: ServiceFactory) -> None:
    reply = make_service().handle_line(b"{" + b" " * 9000 + b"}\n")

    assert reply == {"rejected": "request too large"}


@pytest.mark.parametrize(
    "line",
    [b"nope\n", b"[]\n", b'{"op":"other"}\n', b'{"op":"sign","tx":"x","context":{}}\n'],
)
def test_rejects_malformed_request(make_service: ServiceFactory, line: bytes) -> None:
    assert set(make_service().handle_line(line)) == {"rejected"}


# --- batas jumlah -------------------------------------------------------------------------


def test_rejects_over_per_transaction_limit(make_service: ServiceFactory, keypair: Keypair) -> None:
    tx = _swap(keypair, in_amount=600_000_000)

    reply = _sign(make_service(), tx, tb.swap_context(in_amount=600_000_000))

    assert "per-transaction limit" in reply["rejected"]


def test_daily_limit_persists_across_restart(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    tx = tb.encode_v0(w, tb.sol_to_usdc(w, in_amount=400_000_000))
    ctx = tb.swap_context(in_amount=400_000_000)
    first = make_service()
    assert "signed_tx" in _sign(first, tx, ctx)
    assert "signed_tx" in _sign(first, tx, ctx)

    restarted = make_service()  # ledger baru di file DB yang sama
    reply = _sign(restarted, tx, ctx)

    assert "daily limit" in reply["rejected"]
    assert "0.800000000 already signed today" in reply["rejected"]
    tomorrow = make_service(now=NOW + timedelta(days=1))
    assert "signed_tx" in _sign(tomorrow, tx, ctx)


def test_rejected_requests_do_not_consume_daily_limit(
    make_service: ServiceFactory, keypair: Keypair, db_path: Path
) -> None:
    w = keypair.pubkey()
    service = make_service()
    bad = tb.encode_v0(w, [*tb.sol_to_usdc(w), tb.cu_price()])
    _sign(service, bad, tb.swap_context())

    ledger = SignerLedger(db_path)
    assert ledger.signed_on(str(tb.WSOL), NOW.date().isoformat()) == Decimal(0)
    ledger.close()


def test_per_day_limit_is_per_mint(make_service: ServiceFactory, keypair: Keypair) -> None:
    config = tb.signer_config()
    service = make_service(config)
    w = keypair.pubkey()
    for _ in range(2):
        tx = tb.encode_v0(w, tb.sol_to_usdc(w, in_amount=500_000_000))
        assert "signed_tx" in _sign(service, tx, tb.swap_context(in_amount=500_000_000))

    wsol_out = tb.Route(w, tb.USDC, tb.WSOL, 40_000_000, 200_000_000).instruction()
    ctx = tb.swap_context(40_000_000, 1, input_mint=str(tb.USDC), output_mint=str(tb.WSOL))

    assert "signed_tx" in _sign(service, tb.encode_v0(w, [wsol_out]), ctx)


def test_transfer_self_must_declare_wrapped_sol(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    tx = tb.encode_v0(w, [tb.sol_transfer(w, w, 1_000)])
    ctx = SignContext("transfer_self", str(tb.USDC), str(tb.USDC), 1_000, 0)

    assert "wrapped SOL mint" in _sign(make_service(), tx, ctx)["rejected"]


def test_transfer_self_may_not_use_lookup_tables(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    table = AddressLookupTableAccount(Pubkey.new_unique(), [OTHER])
    ix = Instruction(
        p.SYSTEM, bytes(12), [AccountMeta(w, True, True), AccountMeta(OTHER, False, True)]
    )
    tx = tb.encode_v0(w, [ix], [table])

    assert "lookup tables" in _sign(make_service(), tx, tb.self_context())["rejected"]


@pytest.mark.parametrize(
    ("ctx", "reason"),
    [
        (tb.swap_context(in_amount=0), "must be positive"),
        (tb.swap_context(output_mint=str(tb.WSOL)), "must differ"),
    ],
)
def test_rejects_inconsistent_context(
    make_service: ServiceFactory, keypair: Keypair, ctx: SignContext, reason: str
) -> None:
    assert reason in _sign(make_service(), _swap(keypair), ctx)["rejected"]


def test_unexpected_error_is_rejected_without_detail(
    make_service: ServiceFactory, keypair: Keypair, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: object, **kwargs: object) -> object:
        raise RuntimeError("boom")

    monkeypatch.setattr("taos.signer.policy.evaluate", boom)

    reply = _sign(make_service(), _swap(keypair), tb.swap_context())

    assert reply == {"rejected": "internal signer error; see the signer log"}
