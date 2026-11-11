"""Dekode penuh instruksi route Jupiter v6 (review #133 C1/C2) dan transaksi Jupiter nyata."""

import base64
import json
import struct
from decimal import Decimal
from pathlib import Path

import pytest
from solders.keypair import Keypair
from solders.pubkey import Pubkey

from taos.signer import jupiter
from taos.signer import programs as p
from taos.signer.policy import evaluate
from taos.signer.protocol import SignContext
from taos.signer.txview import PolicyViolation, decode_transaction
from tests.unit.signer import txbuild as tb
from tests.unit.signer.conftest import ServiceFactory
from tests.unit.signer.test_policy import _sign

FIXTURES = Path(__file__).parents[2] / "fixtures" / "jupiter_swaps.json"
ROUTES = json.loads(FIXTURES.read_text())["swaps"]
STEP = tb.WHIRLPOOL_STEP


def _route(**kw: object) -> tb.Route:
    base: dict[str, object] = {
        "wallet": Pubkey.new_unique(),
        "input_mint": tb.WSOL,
        "output_mint": tb.USDC,
        "in_amount": 100_000_000,
        "quoted_out": 15_000_000,
    }
    return tb.Route(**{**base, **kw})  # type: ignore[arg-type]


# --- dekoder ------------------------------------------------------------------------------


def test_decodes_shared_route_fully() -> None:
    route = jupiter.decode_route(_route().args())

    assert route.shared
    assert route.in_amount == 100_000_000
    assert route.quoted_out == 15_000_000
    assert route.min_out == 15_000_000 * 9950 // 10000
    assert [(s.variant, s.percent, s.input_index, s.output_index) for s in route.steps] == [
        (17, 100, 0, 1)
    ]


def test_trailing_bytes_are_rejected() -> None:
    # Argumen asli di depan, ekor 19 byte palsu di belakang: dulu lolos (C1).
    real = _route(in_amount=900_000_000, platform_fee_bps=255).args()
    fake_tail = struct.pack("<QQHB", 100_000_000, 15_000_000, 50, 0)

    with pytest.raises(PolicyViolation, match="trailing"):
        jupiter.decode_route(real + fake_tail)


@pytest.mark.parametrize(
    "steps",
    [
        tb.plan(bytes([7, 100, 0, 1])),  # Raydium v4: tidak dipin
        tb.plan(bytes([29]) + bytes(16) + bytes([100, 0, 1])),  # Symmetry
        tb.plan(bytes([200, 100, 0, 1])),  # tag di luar IDL
    ],
)
def test_unknown_swap_variant_rejected(steps: bytes) -> None:
    with pytest.raises(PolicyViolation, match="swap variant"):
        jupiter.decode_route(_route(route_plan=steps).args())


@pytest.mark.parametrize(
    ("steps", "reason"),
    [
        (tb.plan(), "empty"),
        (tb.plan(bytes([17, 2, 100, 0, 1])), "payload"),
        (tb.plan(bytes([17, 1, 0, 0, 1])), "percent"),
        (tb.plan(bytes([17, 1, 101, 0, 1])), "percent"),
        (tb.plan(bytes([17, 1, 60, 0, 1])), "percent"),
        (tb.plan(bytes([17, 1, 100, 0, 5])), "index"),
        (tb.plan(bytes([17, 1, 100, 1, 1])), "index"),
        (tb.plan(bytes([17, 1, 100, 1, 0])), "index"),
        (struct.pack("<I", 1000) + STEP, "too short"),
        (struct.pack("<I", 1) + STEP[:3], "range|short|trailing"),
    ],
)
def test_malformed_route_plan_rejected(steps: bytes, reason: str) -> None:
    with pytest.raises(PolicyViolation, match=reason):
        jupiter.decode_route(_route(route_plan=steps).args())


def test_two_hop_split_route_accepted() -> None:
    steps = tb.plan(
        bytes([17, 1, 50, 0, 1]),
        bytes([38, 50, 0, 1]),
        bytes([26, 100, 1, 2]),
    )

    route = jupiter.decode_route(_route(route_plan=steps).args())

    assert len(route.steps) == 3


def test_platform_fee_rejected() -> None:
    with pytest.raises(PolicyViolation, match="platform fee"):
        jupiter.decode_route(_route(platform_fee_bps=1).args())


def test_platform_fee_account_must_be_the_none_sentinel(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    ixs = tb.sol_to_usdc(w)
    ixs[6] = tb.Route(
        w, tb.WSOL, tb.USDC, 100_000_000, 15_000_000, platform_fee_account=tb.OTHER
    ).instruction()

    reply = _sign(make_service(), tb.encode_v0(w, ixs), tb.swap_context())

    assert "platform fee account" in reply["rejected"]


# --- C2: akun pool/remaining --------------------------------------------------------------


@pytest.mark.parametrize("program", [p.TOKEN, p.TOKEN_2022])
def test_foreign_wallet_ata_as_pool_account_rejected(
    make_service: ServiceFactory, keypair: Keypair, program: Pubkey
) -> None:
    w = keypair.pubkey()
    other_mint = Pubkey.new_unique()
    ixs = tb.sol_to_usdc(w, pool_accounts=(other_mint, tb.ata(w, other_mint, program)))

    reply = _sign(make_service(), tb.encode_v0(w, ixs), tb.swap_context())

    assert "another token account of the wallet" in reply["rejected"]


def test_registered_mint_ata_as_pool_account_rejected(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    bonk = Pubkey.new_unique()
    config = tb.signer_config_with(bonk)
    ixs = tb.sol_to_usdc(w, pool_accounts=(tb.ata(w, bonk),))

    reply = _sign(make_service(config), tb.encode_v0(w, ixs), tb.swap_context())

    assert "another token account of the wallet" in reply["rejected"]


def test_declared_atas_and_wallet_allowed_as_pool_accounts(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    # AMM (mis. Whirlpool) memakai wallet sebagai authority dan ATA input/output di leg-nya.
    w = keypair.pubkey()
    pools = (Pubkey.new_unique(), w, tb.ata(w, tb.WSOL), tb.ata(w, tb.USDC))
    ixs = tb.sol_to_usdc(w, pool_accounts=pools)

    assert "signed_tx" in _sign(make_service(), tb.encode_v0(w, ixs), tb.swap_context())


# --- transaksi Jupiter nyata --------------------------------------------------------------


class _Usage:
    def signed_amount(self, mint: str) -> Decimal:
        return Decimal(0)

    def fee_lamports(self) -> int:
        return 0


@pytest.mark.parametrize("fixture", ROUTES, ids=[r["name"] for r in ROUTES])
def test_real_jupiter_transactions_pass_policy(fixture: dict[str, str]) -> None:
    view = decode_transaction(fixture["tx"])
    ctx = SignContext(
        "swap",
        fixture["input_mint"],
        fixture["output_mint"],
        int(fixture["in_amount"]),
        int(fixture["min_out"]),
    )
    config = tb.signer_config(max_compute_unit_price_micro_lamports=1_000_000)

    approval = evaluate(view, ctx, Pubkey.from_string(fixture["wallet"]), config, _Usage())

    assert approval.min_out >= int(fixture["min_out"])


@pytest.mark.parametrize("fixture", ROUTES, ids=[r["name"] for r in ROUTES])
def test_real_jupiter_transactions_with_trailing_bytes_rejected(fixture: dict[str, str]) -> None:
    raw = base64.b64decode(fixture["tx"])
    view = decode_transaction(fixture["tx"])
    jup = next(ix for ix in view.instructions if view.program_id(ix) == p.JUPITER_V6)

    route = jupiter.decode_route(bytes(jup.data))

    assert route.in_amount == int(fixture["in_amount"])
    with pytest.raises(PolicyViolation, match="trailing"):
        jupiter.decode_route(bytes(jup.data) + bytes(19))
    assert raw  # transaksi utuh tetap bisa didekode
