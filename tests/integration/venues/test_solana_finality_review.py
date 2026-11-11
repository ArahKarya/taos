"""Review cabang sisa venue Solana: M1 (backlog finality terbatas), M2 (tanpa suspect palsu),
M3 (suspect bisa pulih, peringatan tahan restart), M4 (akun token bukan ATA), L3 (teks)."""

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
from taos.venues.base import OrderRequest
from taos.venues.solana_codec import SolanaRpcError
from taos.venues.solana_dex import LiveDexSettings, SolanaDexVenue
from taos.venues.solana_swaps import SwapFill, SwapOrder, SwapStore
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
    def candles(self, *args: object, **kwargs: object) -> list[object]:
        raise AssertionError("not used")

    def quote(self, symbol: str) -> PriceQuote:
        return PriceQuote("binance", symbol, D(80), D(80), D(80), T0, T0)


class Rig:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.clock = Clock()
        self.source = JupiterQuoteSource(
            TOKENS, _Reference(), client=FakeJupiter().client(), clock=self.clock,  # type: ignore[arg-type]
            sleep=lambda _s: None, monotonic=lambda: self.clock.monotonic() * 100,
            settings=JupiterSettings(quote_notional=D(10), max_quote_age=timedelta(hours=1)),
        )  # fmt: skip
        self.source.quote("SOL/USDC")
        self.chain = FakeChain(self.clock)
        self.alerts: list[str] = []
        self.fail_alerts = False
        self.store = SwapStore(conn, "jup", clock=self.clock)
        self.venue = self.new_venue()

    def notify(self, text: str) -> None:
        if self.fail_alerts:
            raise OSError("outbox unavailable")
        self.alerts.append(text)

    def new_venue(self) -> SolanaDexVenue:
        return SolanaDexVenue(
            "jup", source=self.source, builder=FakeBuilder(), signer=FakeSigner(),
            rpc=self.chain, store=SwapStore(self.conn, "jup", clock=self.clock),
            clock=self.clock, notify=self.notify,
            settings=LiveDexSettings(swaps_enabled=True, slippage_bps=50,
                                     emergency_slippage_pct=D(3)),
        )  # fmt: skip

    def filled(self, cid: str, counter: int, slot: int = 501) -> None:
        """Baris fill confirmed langsung di tabel (seperti sesudah konfirmasi)."""
        order = SwapOrder(cid, "SOL/USDC", "buy", D("0.1"), USDC_MINT, SOL_MINT, 1, 1)
        row = self.store.insert_pending(order, signature=sig(counter), blockhash="bh",
                                        last_valid_block_height=1000)  # fmt: skip
        self.store.finish(row, "confirmed", fill=SwapFill(D("0.1"), D(83), D(0), "SOL", slot))
        self.chain.land(sig(counter), Effect(0, 0))  # transaksi ada on-chain (slot 501)
        self.clock.advance(1)

    def sync(self) -> None:
        self.venue.fetch_fills(self.clock() - timedelta(days=1))

    def finality(self, cid: str = "c1") -> str:
        row = self.store.get(cid)
        assert row is not None
        return row.finality


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    connection = db.open_database(tmp_path / "trades.db", "trades")
    yield Rig(connection)
    connection.close()


def _gone(rig: Rig, counter: int = 1) -> None:
    """Transaksi tidak (lagi) terlihat di finalized, jauh di atas margin slot."""
    rig.chain.unfinalized.add(sig(counter))
    rig.chain.current_slot = 501 + 500


# --- M1 ------------------------------------------------------------------------------------


def test_finality_checks_are_capped_per_call_oldest_first(rig: Rig) -> None:
    for i in range(1, 8):
        rig.filled(f"c{i}", i)

    rig.sync()

    assert rig.chain.finalized_calls == [sig(i) for i in range(1, 6)]
    assert [rig.finality(f"c{i}") for i in range(1, 8)] == ["finalized"] * 5 + ["unchecked"] * 2
    rig.sync()
    assert rig.finality("c7") == "finalized"


def test_transient_rpc_error_stops_the_finality_pass(rig: Rig) -> None:
    for i in range(1, 4):
        rig.filled(f"c{i}", i)
    rig.chain.tx_error = SolanaRpcError("busy", transient=True)

    rig.sync()

    assert len(rig.chain.finalized_calls) == 1
    assert rig.finality("c1") == "unchecked"


def test_migration_marks_existing_confirmed_rows_legacy(tmp_path: Path) -> None:
    connection = db.connect(tmp_path / "old.db")
    db.apply_migrations(connection, [m for m in db.load_migrations("trades") if m.version < 9])
    store = SwapStore(connection, "jup", clock=Clock())
    order = SwapOrder("old", "SOL/USDC", "buy", D("0.1"), USDC_MINT, SOL_MINT, 1, 1)
    row = store.insert_pending(order, signature=sig(9), blockhash="bh",
                               last_valid_block_height=1)  # fmt: skip
    connection.execute(
        "UPDATE solana_swaps SET status = 'confirmed', filled_qty = '0.1', price = '83',"
        " fee = '0', fee_asset = 'SOL', slot = 5, settled_at = created_at"
        " WHERE client_order_id = ?", (row.client_order_id,),
    )  # fmt: skip

    db.migrate(connection, "trades")

    migrated = SwapStore(connection, "jup", clock=Clock()).get("old")
    assert migrated is not None
    assert migrated.finality == "legacy"
    assert SwapStore(connection, "jup", clock=Clock()).finality_candidates(10) == ()
    connection.close()


# --- M2 ------------------------------------------------------------------------------------


def test_missing_needs_two_separate_observations(rig: Rig) -> None:
    rig.filled("c1", 1)
    _gone(rig)

    rig.sync()
    assert rig.finality() == "unchecked"
    assert rig.alerts == []

    rig.sync()
    assert rig.finality() == "suspect"
    assert len(rig.alerts) == 1


@pytest.mark.parametrize("old", [False, True])
def test_unknown_slot_or_old_rows_are_never_judged_missing(rig: Rig, old: bool) -> None:
    rig.filled("c1", 1, slot=501 if old else 0)  # slot 0 = `taos dex resolve`
    _gone(rig)
    if old:
        rig.clock.advance(2 * 3600)  # fill sudah lama: RPC bisa memangkas riwayat

    for _ in range(8):
        rig.sync()

    assert rig.finality() == "unverified"
    assert rig.alerts == []
    calls = len(rig.chain.finalized_calls)
    rig.sync()
    assert len(rig.chain.finalized_calls) == calls  # berhenti dicek


# --- M3 ------------------------------------------------------------------------------------


def test_suspect_fill_recovers_when_the_transaction_appears(rig: Rig) -> None:
    rig.filled("c1", 1)
    _gone(rig)
    rig.sync()
    rig.sync()
    assert rig.finality() == "suspect"

    rig.chain.unfinalized.clear()
    rig.sync()

    assert rig.finality() == "finalized"


def test_suspect_rechecks_are_bounded(rig: Rig) -> None:
    rig.filled("c1", 1)
    _gone(rig)
    for _ in range(10):
        rig.sync()
    calls = len(rig.chain.finalized_calls)

    rig.sync()

    assert rig.finality() == "suspect"
    assert len(rig.chain.finalized_calls) == calls


def test_failed_alert_is_retried_and_survives_a_restart(rig: Rig) -> None:
    rig.filled("c1", 1)
    _gone(rig)
    rig.fail_alerts = True
    rig.sync()
    rig.sync()
    assert rig.finality() == "suspect"
    assert rig.alerts == []

    rig.fail_alerts = False
    rig.venue = rig.new_venue()  # restart: penanda di tabel, bukan di memori
    rig.sync()
    assert len(rig.alerts) == 1

    rig.venue = rig.new_venue()
    rig.sync()
    assert len(rig.alerts) == 1  # sudah terkirim: tidak diulang


# --- M4 ------------------------------------------------------------------------------------


def test_token_accounts_outside_the_ata_are_warned_not_counted(rig: Rig) -> None:
    assert rig.venue.token_account_warnings() == ()

    rig.chain.extra_units[USDC_MINT] = 5_000_000

    (warning,) = rig.venue.token_account_warnings()
    assert "USDC" in warning
    assert "105" in warning  # seluruh akun milik wallet
    assert "100" in warning  # ATA saja (yang dihitung)
    assert rig.venue.balances()["USDC"].total == D(100)


# --- L3 ------------------------------------------------------------------------------------


def test_insufficient_funds_alert_says_only_this_call_did_not_broadcast(rig: Rig) -> None:
    rig.chain.send_mode = "rejected_funds"

    rig.venue.place(OrderRequest("c9", "SOL/USDC", "buy", "market", D("0.1")))

    assert "this call did not broadcast" in rig.alerts[0]
    assert "Nothing was broadcast" not in rig.alerts[0]
