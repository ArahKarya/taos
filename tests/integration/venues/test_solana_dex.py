"""F7-3 (#130): venue Solana live — swap Jupiter ditandatangani signer, fill dari saldo transaksi.

Semua dengan tiruan (Jupiter, signer, RPC). Yang dibuktikan: fill dari saldo transaksi (bukan
quote), signature dicatat sebelum dikirim, tidak ada swap baru sebelum EXPIRED/FAILED, swap live
ditolak tanpa kedua flag, penolakan signer = order ditolak (fail-closed), dan restart melanjutkan
konfirmasi signature yang sama.
"""

import json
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
from taos.venues.solana_dex import LiveDexSettings, SolanaDexVenue
from taos.venues.solana_jupiter import PINNED_DEXES
from taos.venues.solana_swaps import SwapStore
from tests.integration.venues.solana_live_fakes import (
    LAST_VALID,
    TX_FEE,
    USDC_MINT,
    WALLET,
    Clock,
    Effect,
    FakeBuilder,
    FakeChain,
    FakeSigner,
    sig,
)
from tests.unit.marketdata.jupiter_fake import SOL_MINT, FakeJupiter

D = Decimal
TOKENS = {"SOL": Token("SOL", SOL_MINT, 9, "SOL/USDT"), "USDC": Token("USDC", USDC_MINT, 6)}


class _Reference:
    def candles(self, *args: object, **kwargs: object) -> list[object]:
        raise AssertionError("not used")

    def quote(self, symbol: str) -> PriceQuote:
        raise AssertionError("not used")


class Rig:
    def __init__(self, conn: sqlite3.Connection, *, enabled: bool = True) -> None:
        self.clock = Clock()
        self.jupiter = FakeJupiter()
        self.source = JupiterQuoteSource(
            TOKENS, _Reference(), client=self.jupiter.client(), clock=self.clock,  # type: ignore[arg-type]
            sleep=lambda _s: None, monotonic=lambda: self.clock.monotonic() * 100,
            settings=JupiterSettings(quote_notional=D(10), max_quote_age=timedelta(hours=1)),
        )  # fmt: skip
        self.source.quote("SOL/USDC")  # feed sudah berjalan: ada quote ter-cache
        self.signer = FakeSigner()
        self.builder = FakeBuilder()
        self.chain = FakeChain(self.clock)
        self.conn = conn
        self.settings = LiveDexSettings(swaps_enabled=enabled, slippage_bps=50,
                                        emergency_slippage_pct=D(3))  # fmt: skip
        self.venue = self.new_venue()

    def new_venue(self) -> SolanaDexVenue:
        store = SwapStore(self.conn, "jup", clock=self.clock)
        return SolanaDexVenue("jup", source=self.source, builder=self.builder,
                              signer=self.signer, rpc=self.chain, store=store,
                              settings=self.settings, clock=self.clock)  # fmt: skip


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = db.open_database(tmp_path / "trades.db", "trades")
    yield connection
    connection.close()


def _buy(cid: str = "c1", qty: str = "0.1") -> OrderRequest:
    return OrderRequest(cid, "SOL/USDC", "buy", "market", D(qty))


def _sell(cid: str = "s1", qty: str = "0.5") -> OrderRequest:
    return OrderRequest(cid, "SOL/USDC", "sell", "market", D(qty), reduce_only=True)


def test_buy_signs_the_quoted_swap_and_fills_from_transaction_balances(
    conn: sqlite3.Connection,
) -> None:
    rig = Rig(conn)
    # Saldo transaksi: 0.099 SOL masuk untuk 8.33 USDC, berbeda dari outAmount quote (~0.09999).
    rig.chain.next_effect = Effect(lamports=99_000_000, usdc_units=-8_330_000)

    ack = rig.venue.place(_buy())

    assert ack.accepted
    assert ack.status == "FILLED"
    assert ack.venue_order_id == sig(1)
    context = rig.signer.contexts[0]
    raw = json.loads(rig.builder.quotes[0])
    assert (context.purpose, context.input_mint, context.output_mint) == ("swap", USDC_MINT,
                                                                          SOL_MINT)  # fmt: skip
    assert context.in_amount == int(raw["inAmount"]) == 8_330_083  # floor(0.1 x ask cache)
    assert context.min_out_amount == int(raw["otherAmountThreshold"])
    assert rig.builder.users == [WALLET]
    assert rig.jupiter.requests[-1].url.params["dexes"] == PINNED_DEXES
    order = rig.venue.get_order("c1")
    assert order is not None
    assert order.status == "FILLED"
    assert order.filled_qty == D("0.099")
    (fill,) = rig.venue.fetch_fills(rig.clock() - timedelta(minutes=1))
    assert (fill.qty, fill.fee, fill.fee_asset) == (D("0.099"), D(TX_FEE).scaleb(-9), "SOL")
    assert fill.price == (D("8.33") / D("0.099")).quantize(D("1e-12"))
    assert fill.venue_fill_id == sig(1)


def test_sell_is_exact_in_base_and_fills_proceeds_from_balances(conn: sqlite3.Connection) -> None:
    rig = Rig(conn)
    rig.chain.next_effect = Effect(lamports=-500_000_000, usdc_units=41_000_000)

    ack = rig.venue.place(_sell())

    assert ack.status == "FILLED"
    assert rig.signer.contexts[0].in_amount == 500_000_000
    (fill,) = rig.venue.fetch_fills(rig.clock() - timedelta(minutes=1))
    assert (fill.side, fill.qty, fill.price) == ("sell", D("0.5"), D("82"))


def test_live_swaps_are_refused_without_both_flags(conn: sqlite3.Connection) -> None:
    rig = Rig(conn, enabled=False)

    ack = rig.venue.place(_sell())

    assert not ack.accepted
    assert "live swaps are disabled" in ack.reason
    assert "manually" in ack.reason
    assert rig.signer.contexts == []
    assert rig.builder.quotes == []
    assert rig.chain.sent == []
    assert rig.venue.place(_sell()).reason == ack.reason  # idempoten, tetap tanpa jaringan


def test_signer_rejection_rejects_the_order_and_sends_nothing(conn: sqlite3.Connection) -> None:
    rig = Rig(conn)
    rig.signer.reject = "swap is disabled (signer.allow_swap is false)"

    ack = rig.venue.place(_buy())

    assert not ack.accepted
    assert "signer rejected" in ack.reason
    assert rig.chain.sent == []
    order = rig.venue.get_order("c1")
    assert order is not None
    assert order.status == "VENUE_REJECTED"


def test_signer_unavailable_is_a_backoff_with_nothing_recorded(conn: sqlite3.Connection) -> None:
    rig = Rig(conn)
    rig.signer.unavailable = True

    with pytest.raises(VenueBackoffError):
        rig.venue.place(_buy())

    assert rig.chain.sent == []
    assert rig.venue.get_order("c1") is None


def test_signature_is_persisted_before_the_transaction_is_sent(conn: sqlite3.Connection) -> None:
    rig = Rig(conn)
    seen: list[tuple[str | None, str]] = []

    def check(signature: str) -> None:
        row = rig.new_venue().get_order("c1")  # pembaca baru = seperti setelah crash
        seen.append((row.venue_order_id if row else None, row.status if row else "missing"))
        assert signature == sig(1)

    rig.chain.on_send = check
    rig.chain.land_on_send = False

    rig.venue.place(_buy())

    assert seen == [(sig(1), "SUBMITTED")]


def test_uncertain_send_never_builds_a_second_swap_before_expiry(conn: sqlite3.Connection) -> None:
    rig = Rig(conn)
    rig.chain.send_mode, rig.chain.land_on_send = "uncertain", False

    first = rig.venue.place(_buy("c1"))

    assert first.accepted
    assert first.status == "SUBMITTED"
    assert first.venue_order_id == sig(1)
    assert [o.client_order_id for o in rig.venue.open_orders()] == ["c1"]
    with pytest.raises(VenueBackoffError, match="unconfirmed"):
        rig.venue.place(_buy("c2"))
    assert len(rig.builder.quotes) == 1
    assert rig.chain.sent == [sig(1)]
    rig.chain.height = LAST_VALID + 1  # lewat lastValid tetapi belum sejauh margin: belum pasti
    assert rig.venue.get_order("c1").status == "SUBMITTED"  # type: ignore[union-attr]
    with pytest.raises(VenueBackoffError):
        rig.venue.place(_buy("c2"))

    rig.chain.height = LAST_VALID + 100
    expired = rig.venue.get_order("c1")

    assert expired is not None
    assert expired.status == "EXPIRED"
    assert expired.filled_qty == 0
    rig.chain.send_mode, rig.chain.land_on_send = "ok", True
    rig.clock.advance(3)  # jeda per simbol setelah swap kedaluwarsa (LOW 6)
    rig.builder.last_valid = rig.chain.height + 150  # blockhash baru dari Jupiter
    assert rig.venue.place(_buy("c2")).status == "FILLED"
    assert rig.chain.sent == [sig(1), sig(2)]


def test_uncertain_send_that_lands_later_is_adopted_as_a_fill(conn: sqlite3.Connection) -> None:
    rig = Rig(conn)
    rig.chain.send_mode, rig.chain.land_on_send = "uncertain", False
    rig.chain.next_effect = Effect(lamports=100_000_000, usdc_units=-8_330_000)
    rig.venue.place(_buy())

    rig.chain.land(sig(1))
    order = rig.new_venue().get_order("c1")  # restart: konfirmasi dilanjutkan dari tabel

    assert order is not None
    assert order.status == "FILLED"
    assert order.filled_qty == D("0.1")
    assert len(rig.venue.fetch_fills(rig.clock() - timedelta(minutes=5))) == 1
    assert rig.chain.sent == [sig(1)]


def test_send_rejection_that_proves_nothing_still_waits_for_expiry(
    conn: sqlite3.Connection,
) -> None:
    rig = Rig(conn)
    rig.chain.send_mode = "rejected_unsafe"  # blockhash_not_found: salinan lama bisa mendarat

    ack = rig.venue.place(_buy())

    assert ack.accepted
    assert ack.status == "SUBMITTED"
    with pytest.raises(VenueBackoffError):
        rig.venue.place(_buy("c2"))


def test_send_rejection_safe_to_rebuild_rejects_the_order(conn: sqlite3.Connection) -> None:
    rig = Rig(conn)
    rig.chain.send_mode = "rejected_safe"

    ack = rig.venue.place(_buy())

    assert not ack.accepted
    assert "signature_invalid" in ack.reason
    rig.chain.send_mode = "ok"
    assert rig.venue.place(_buy("c2")).status == "FILLED"


def test_failed_transaction_ends_the_order_without_a_fill(conn: sqlite3.Connection) -> None:
    rig = Rig(conn)
    rig.chain.next_effect = Effect(0, 0, err={"InstructionError": [3, {"Custom": 6001}]})

    ack = rig.venue.place(_buy())

    assert not ack.accepted
    assert "failed on-chain" in ack.reason
    assert rig.venue.get_order("c1").status == "EXPIRED"  # type: ignore[union-attr]
    assert rig.venue.fetch_fills(rig.clock() - timedelta(minutes=1)) == ()


def test_place_is_idempotent_per_client_order_id(conn: sqlite3.Connection) -> None:
    rig = Rig(conn)
    rig.venue.place(_buy())

    again = rig.new_venue().place(_buy())

    assert again.status == "FILLED"
    assert rig.chain.sent == [sig(1)]
    assert len(rig.builder.quotes) == 1


def test_selling_more_than_the_wallet_holds_is_refused(conn: sqlite3.Connection) -> None:
    rig = Rig(conn)

    ack = rig.venue.place(_sell(qty="2.5"))

    assert not ack.accepted
    assert "no shorts" in ack.reason
    assert rig.builder.quotes == []


def test_only_market_orders_are_accepted(conn: sqlite3.Connection) -> None:
    rig = Rig(conn)
    stop = OrderRequest("st", "SOL/USDC", "sell", "stop_market", D("0.1"), trigger_price=D(80),
                        reduce_only=True)  # fmt: skip

    ack = rig.venue.place(stop)

    assert not ack.accepted
    assert "market" in ack.reason
    assert not rig.venue.capabilities().native_stop


def test_balances_come_from_the_wallet_without_floats(conn: sqlite3.Connection) -> None:
    rig = Rig(conn)

    balances = rig.venue.balances()

    assert balances["SOL"].total == D("2")
    assert balances["USDC"].total == D("100")
    assert all(isinstance(b.free, Decimal) for b in balances.values())


def test_opening_swap_above_slippage_is_rejected(conn: sqlite3.Connection) -> None:
    rig = Rig(conn)
    rig.jupiter.impact_per_quote = D("0.01")  # 8 USDC x 1% per USDC = 8% impact

    ack = rig.venue.place(_buy())

    assert not ack.accepted
    assert "price impact" in ack.reason
    assert rig.signer.contexts == []


def test_landed_swap_with_unreadable_balances_stays_pending_and_blocks(
    conn: sqlite3.Connection,
) -> None:
    rig = Rig(conn)
    rig.chain.next_effect = Effect(0, 0)  # mendarat tanpa perpindahan saldo yang bisa dibaca

    ack = rig.venue.place(_buy())

    assert ack.accepted
    assert ack.status == "SUBMITTED"  # tidak pernah menebak fill dari quote
    with pytest.raises(VenueBackoffError):
        rig.venue.place(_buy("c2"))
    assert rig.venue.fetch_fills(rig.clock() - timedelta(minutes=1)) == ()
