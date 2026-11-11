"""Review keamanan #130: H1 (place tidak pernah gagal setelah kirim), M2 (swap macet: alert,
batas lastValidBlockHeight), M3 (fee dinilai dalam token quote), LOW 6/7/9."""

import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from taos.domain.onchain import Token
from taos.domain.types import PriceQuote
from taos.journal import db
from taos.marketdata.jupiter import JupiterQuoteSource, JupiterSettings
from taos.venues.base import OrderRequest, VenueBackoffError
from taos.venues.solana_codec import SolanaRpcError
from taos.venues.solana_dex import LiveDexSettings, SolanaDexVenue
from taos.venues.solana_swaps import SwapStore
from tests.integration.venues.solana_live_fakes import (
    JUP_MINT,
    T0,
    USDC_MINT,
    Clock,
    Effect,
    FakeBuilder,
    FakeChain,
    FakeSigner,
    sig,
)
from tests.unit.marketdata.jupiter_fake import SOL_MINT, FakeJupiter

D = Decimal
TOKENS = {
    "SOL": Token("SOL", SOL_MINT, 9, "SOL/USDT"),
    "USDC": Token("USDC", USDC_MINT, 6),
    "JUP": Token("JUP", JUP_MINT, 6, "JUP/USDT"),
}


class _Reference:
    sol: Decimal | None = D(80)

    def candles(self, *args: object, **kwargs: object) -> list[object]:
        raise AssertionError("not used")

    def quote(self, symbol: str) -> PriceQuote:
        if self.sol is None:
            raise LookupError("reference down")
        return PriceQuote("binance", symbol, self.sol, self.sol, self.sol, T0, T0)


class Rig:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.clock = Clock()
        self.reference = _Reference()
        self.source = JupiterQuoteSource(
            TOKENS, self.reference, client=FakeJupiter().client(), clock=self.clock,  # type: ignore[arg-type]
            sleep=lambda _s: None, monotonic=lambda: self.clock.monotonic() * 100,
            settings=JupiterSettings(quote_notional=D(10), max_quote_age=timedelta(hours=1)),
        )  # fmt: skip
        self.source.quote("SOL/USDC")
        self.source.quote("JUP/USDC")
        self.signer, self.builder = FakeSigner(), FakeBuilder()
        self.chain = FakeChain(self.clock)
        self.alerts: list[str] = []
        self.venue = SolanaDexVenue(
            "jup", source=self.source, builder=self.builder, signer=self.signer,
            rpc=self.chain, store=SwapStore(conn, "jup", clock=self.clock), clock=self.clock,
            settings=LiveDexSettings(swaps_enabled=True, slippage_bps=50,
                                     emergency_slippage_pct=D(3)),
            notify=self.alerts.append,
        )  # fmt: skip


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    connection = db.open_database(tmp_path / "trades.db", "trades")
    yield Rig(connection)
    connection.close()


def _buy(cid: str = "c1", symbol: str = "SOL/USDC", qty: str = "0.1") -> OrderRequest:
    return OrderRequest(cid, symbol, "buy", "market", D(qty))


# --- H1 ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        SolanaRpcError("getTransaction failed (-32602): bad", transient=False, code=-32602),
        RuntimeError("unexpected"),
    ],
)
def test_errors_after_send_keep_the_swap_pending(rig: Rig, error: Exception) -> None:
    rig.chain.tx_error = error

    ack = rig.venue.place(_buy())

    assert ack.accepted
    assert ack.status == "SUBMITTED"
    assert ack.venue_order_id == sig(1)
    assert rig.venue.get_order("c1").status == "SUBMITTED"  # type: ignore[union-attr]
    rig.chain.tx_error = None
    assert rig.venue.get_order("c1").status == "FILLED"  # type: ignore[union-attr]
    assert rig.chain.sent == [sig(1)]


# --- M2 ------------------------------------------------------------------------------------


@pytest.mark.parametrize("last_valid", [900 + 301, 900])
def test_implausible_last_valid_block_height_is_refused_before_signing(
    rig: Rig, last_valid: int
) -> None:
    rig.builder.last_valid = last_valid  # tinggi saat ini 900

    ack = rig.venue.place(_buy())

    assert not ack.accepted
    assert "lastValidBlockHeight" in ack.reason
    assert rig.signer.contexts == []


def test_stuck_pending_swap_alerts_the_operator_once(rig: Rig) -> None:
    rig.chain.send_mode, rig.chain.land_on_send = "uncertain", False
    rig.venue.place(_buy())
    rig.venue.get_order("c1")
    assert rig.alerts == []

    rig.clock.advance(11 * 60)
    rig.venue.get_order("c1")
    rig.venue.get_order("c1")

    assert len(rig.alerts) == 1
    assert "c1" in rig.alerts[0]
    assert "taos dex resolve" in rig.alerts[0]


def test_landed_but_unreadable_swap_alerts_immediately(rig: Rig) -> None:
    rig.chain.next_effect = Effect(0, 0)

    rig.venue.place(_buy())

    assert len(rig.alerts) == 1
    assert "unreadable" in rig.alerts[0]


# --- M3 ------------------------------------------------------------------------------------


def test_non_sol_base_fee_is_booked_in_the_quote_token(rig: Rig) -> None:
    rig.chain.next_effect = Effect(0, -8_330_000, jup_units=100_000)

    rig.venue.place(_buy(symbol="JUP/USDC"))

    (fill,) = rig.venue.fetch_fills(rig.clock() - timedelta(minutes=1))
    assert fill.fee_asset == "USDC"
    assert fill.fee == D("0.002000")  # 25000 lamport x 80 USDC/SOL, dibulatkan ke atas


def test_without_a_sol_price_the_fill_stays_pending(rig: Rig) -> None:
    rig.reference.sol = None
    rig.chain.next_effect = Effect(0, -8_330_000, jup_units=100_000)

    ack = rig.venue.place(_buy(symbol="JUP/USDC"))

    assert ack.status == "SUBMITTED"
    assert rig.venue.fetch_fills(rig.clock() - timedelta(minutes=1)) == ()
    rig.reference.sol = D(80)
    assert len(rig.venue.fetch_fills(rig.clock() - timedelta(minutes=1))) == 1


def test_sol_base_fee_stays_in_sol_so_the_position_matches_the_wallet(rig: Rig) -> None:
    rig.venue.place(_buy())

    (fill,) = rig.venue.fetch_fills(rig.clock() - timedelta(minutes=1))
    assert (fill.fee_asset, fill.fee) == ("SOL", D("0.000025000"))


# --- LOW 6/7/9 -----------------------------------------------------------------------------


def test_failed_swaps_back_off_per_symbol(rig: Rig) -> None:
    rig.chain.next_effect = Effect(0, 0, err={"InstructionError": [3, {"Custom": 6001}]})
    rig.venue.place(_buy("c1"))
    rig.chain.next_effect = None

    with pytest.raises(VenueBackoffError, match="backing off"):
        rig.venue.place(_buy("c2"))
    rig.clock.advance(3)
    assert rig.venue.place(_buy("c3")).status == "FILLED"


def test_overfill_is_recorded_as_received(rig: Rig) -> None:
    rig.chain.next_effect = Effect(110_000_000, -8_330_000)

    rig.venue.place(_buy())

    assert rig.venue.get_order("c1").filled_qty == D("0.11")  # type: ignore[union-attr]


def test_selling_sol_keeps_a_fee_reserve(rig: Rig) -> None:
    ack = rig.venue.place(OrderRequest("s1", "SOL/USDC", "sell", "market", D("1.995")))

    assert not ack.accepted
    assert "reserve" in ack.reason
