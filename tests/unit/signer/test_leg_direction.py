"""Arah tiap leg AMM, program token, dan mint leg dipin (review ulang #133 M1, L3)."""

import pytest
from solders.instruction import Instruction
from solders.keypair import Keypair
from solders.pubkey import Pubkey

from taos.signer import programs as p
from tests.unit.signer import txbuild as tb
from tests.unit.signer.conftest import ServiceFactory
from tests.unit.signer.test_policy import _sign

DIRECTION = "moves tokens between unexpected accounts"
IN_OUT = (100_000_000, 15_000_000)


def _sol_to_usdc(make_service: ServiceFactory, w: Pubkey, jup: Instruction) -> str:
    tx = tb.encode_v0(w, [*tb.sol_to_usdc(w)[:6], jup])
    return _sign(make_service(), tx, tb.swap_context()).get("rejected", "signed")


def _whirlpool(w: Pubkey, a_to_b: int, owner_a: Pubkey, owner_b: Pubkey) -> Instruction:
    steps = tb.plan(bytes([17, a_to_b, 100, 0, 1]))
    leg = tb.whirlpool_leg(w, owner_a, owner_b)
    return tb.plain_route(w, tb.WSOL, tb.USDC, IN_OUT, steps, leg)


# --- M1: arah leg -------------------------------------------------------------------------


@pytest.mark.parametrize("a_to_b", [1, 0])
def test_whirlpool_direction_follows_a_to_b(
    make_service: ServiceFactory, keypair: Keypair, a_to_b: int
) -> None:
    w = keypair.pubkey()
    src, dst = tb.ata(w, tb.WSOL), tb.ata(w, tb.USDC)
    owner_a, owner_b = (src, dst) if a_to_b else (dst, src)

    assert _sol_to_usdc(make_service, w, _whirlpool(w, a_to_b, owner_a, owner_b)) == "signed"


@pytest.mark.parametrize("a_to_b", [1, 0])
def test_reversed_whirlpool_leg_rejected(
    make_service: ServiceFactory, keypair: Keypair, a_to_b: int
) -> None:
    # ATA input/output tertukar terhadap flag a_to_b: leg menjual output ke input.
    w = keypair.pubkey()
    src, dst = tb.ata(w, tb.WSOL), tb.ata(w, tb.USDC)
    owner_a, owner_b = (dst, src) if a_to_b else (src, dst)

    assert DIRECTION in _sol_to_usdc(make_service, w, _whirlpool(w, a_to_b, owner_a, owner_b))


@pytest.mark.parametrize("which", ["input", "output"])
def test_same_ata_on_both_sides_rejected(
    make_service: ServiceFactory, keypair: Keypair, which: str
) -> None:
    w = keypair.pubkey()
    same = tb.ata(w, tb.WSOL if which == "input" else tb.USDC)

    assert DIRECTION in _sol_to_usdc(make_service, w, _whirlpool(w, 1, same, same))


@pytest.mark.parametrize(
    ("leg_builder", "step"),
    [(tb.dlmm_leg, tb.DLMM_STEP), (tb.clmm_leg, tb.CLMM_STEP)],
)
def test_swapped_dlmm_and_clmm_user_accounts_rejected(
    make_service: ServiceFactory, keypair: Keypair, leg_builder: object, step: bytes
) -> None:
    w = keypair.pubkey()
    build = leg_builder  # type: ignore[assignment]
    good = build(w, tb.ata(w, tb.WSOL), tb.ata(w, tb.USDC))  # type: ignore[operator]
    bad = build(w, tb.ata(w, tb.USDC), tb.ata(w, tb.WSOL))  # type: ignore[operator]

    def route(leg: tuple[Pubkey, ...]) -> Instruction:
        return tb.plain_route(w, tb.WSOL, tb.USDC, IN_OUT, tb.plan(step), leg)

    assert _sol_to_usdc(make_service, w, route(good)) == "signed"
    assert DIRECTION in _sol_to_usdc(make_service, w, route(bad))


def test_shared_leg_with_swapped_program_accounts_rejected(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    route = tb.Route(w, tb.WSOL, tb.USDC, *IN_OUT)
    pda_src, pda_dst = route.program_atas()
    reversed_leg = tb.whirlpool_leg(route.program_authority, pda_dst, pda_src)
    jup = tb.Route(w, tb.WSOL, tb.USDC, *IN_OUT, leg=reversed_leg).instruction()

    assert DIRECTION in _sol_to_usdc(make_service, w, jup)


def test_shared_two_hop_intermediate_must_chain(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    # Leg 2 wajib memakai akun perantara yang sama dengan keluaran leg 1.
    w = keypair.pubkey()
    route = tb.Route(w, tb.WSOL, tb.USDC, *IN_OUT)
    authority = route.program_authority
    pda_src, pda_dst = route.program_atas()
    middle, stray = Pubkey.new_unique(), Pubkey.new_unique()
    steps = tb.plan(bytes([17, 1, 100, 0, 1]), bytes([17, 1, 100, 1, 2]))

    def two_hop(second_source: Pubkey) -> Instruction:
        legs = (
            *tb.whirlpool_leg(authority, pda_src, middle),
            *tb.whirlpool_leg(authority, second_source, pda_dst),
        )
        return tb.Route(w, tb.WSOL, tb.USDC, *IN_OUT, route_plan=steps, leg=legs).instruction()

    assert _sol_to_usdc(make_service, w, two_hop(middle)) == "signed"
    assert DIRECTION in _sol_to_usdc(make_service, w, two_hop(stray))


def test_plain_route_may_not_have_intermediate_tokens(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    steps = tb.plan(bytes([17, 1, 100, 0, 1]), bytes([17, 1, 100, 1, 2]))
    legs = (
        *tb.whirlpool_leg(w, tb.ata(w, tb.WSOL), tb.ata(w, tb.USDC)),
        *tb.whirlpool_leg(w, tb.ata(w, tb.USDC), tb.ata(w, tb.WSOL)),
    )
    jup = tb.plain_route(w, tb.WSOL, tb.USDC, IN_OUT, steps, legs)

    assert DIRECTION in _sol_to_usdc(make_service, w, jup)


# --- L3: program token dan mint leg -------------------------------------------------------


@pytest.mark.parametrize("offset", [1])
def test_whirlpool_token_program_pinned(
    make_service: ServiceFactory, keypair: Keypair, offset: int
) -> None:
    w = keypair.pubkey()
    leg = list(tb.whirlpool_leg(w, tb.ata(w, tb.WSOL), tb.ata(w, tb.USDC)))
    leg[offset] = Pubkey.new_unique()
    jup = tb.plain_route(w, tb.WSOL, tb.USDC, IN_OUT, tb.plan(tb.WHIRLPOOL_STEP), tuple(leg))

    assert "token program" in _sol_to_usdc(make_service, w, jup)


@pytest.mark.parametrize(("offset", "reason"), [(12, "token program"), (13, "token program"),
                                                (7, "mint"), (8, "mint")])  # fmt: skip
def test_dlmm_token_programs_and_mints_pinned(
    make_service: ServiceFactory, keypair: Keypair, offset: int, reason: str
) -> None:
    w = keypair.pubkey()
    leg = list(tb.dlmm_leg(w, tb.ata(w, tb.WSOL), tb.ata(w, tb.USDC)))
    leg[offset] = Pubkey.new_unique()
    jup = tb.plain_route(w, tb.WSOL, tb.USDC, IN_OUT, tb.plan(tb.DLMM_STEP), tuple(leg))

    assert reason in _sol_to_usdc(make_service, w, jup)


def test_clmm_token_program_pinned(make_service: ServiceFactory, keypair: Keypair) -> None:
    w = keypair.pubkey()
    leg = list(tb.clmm_leg(w, tb.ata(w, tb.WSOL), tb.ata(w, tb.USDC)))
    leg[9] = Pubkey.new_unique()
    jup = tb.plain_route(w, tb.WSOL, tb.USDC, IN_OUT, tb.plan(tb.CLMM_STEP), tuple(leg))

    assert "token program" in _sol_to_usdc(make_service, w, jup)


def test_token_2022_program_allowed_in_leg(make_service: ServiceFactory, keypair: Keypair) -> None:
    w = keypair.pubkey()
    leg = list(tb.dlmm_leg(w, tb.ata(w, tb.WSOL), tb.ata(w, tb.USDC)))
    leg[13] = p.TOKEN_2022
    jup = tb.plain_route(w, tb.WSOL, tb.USDC, IN_OUT, tb.plan(tb.DLMM_STEP), tuple(leg))

    assert _sol_to_usdc(make_service, w, jup) == "signed"


def test_shared_intermediate_reusing_the_input_account_rejected(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    # Satu akun tidak boleh mewakili dua indeks token (input dan perantara).
    w = keypair.pubkey()
    route = tb.Route(w, tb.WSOL, tb.USDC, *IN_OUT)
    authority = route.program_authority
    pda_src, pda_dst = route.program_atas()
    steps = tb.plan(bytes([17, 1, 100, 0, 1]), bytes([17, 1, 100, 1, 2]))
    legs = (
        *tb.whirlpool_leg(authority, pda_src, pda_src),
        *tb.whirlpool_leg(authority, pda_src, pda_dst),
    )
    jup = tb.Route(w, tb.WSOL, tb.USDC, *IN_OUT, route_plan=steps, leg=legs).instruction()

    assert DIRECTION in _sol_to_usdc(make_service, w, jup)


def test_plain_route_with_unknown_intermediate_account_rejected(
    make_service: ServiceFactory, keypair: Keypair
) -> None:
    w = keypair.pubkey()
    middle = Pubkey.new_unique()
    steps = tb.plan(bytes([17, 1, 100, 0, 1]), bytes([17, 1, 100, 1, 2]))
    legs = (
        *tb.whirlpool_leg(w, tb.ata(w, tb.WSOL), middle),
        *tb.whirlpool_leg(w, middle, tb.ata(w, tb.USDC)),
    )
    jup = tb.plain_route(w, tb.WSOL, tb.USDC, IN_OUT, steps, legs)

    assert "route without shared accounts" in _sol_to_usdc(make_service, w, jup)
