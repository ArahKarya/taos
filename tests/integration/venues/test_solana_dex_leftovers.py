"""Sisa review keamanan venue Solana live: saldo satu panggilan + wSOL, fee transaksi FAILED,
cek ulang finalized (fork), dan penolakan kirim `insufficient_funds`."""

import logging
import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from taos.config import signer_schema
from taos.domain.onchain import Token
from taos.domain.types import PriceQuote
from taos.journal import db
from taos.marketdata.jupiter import JupiterQuoteSource, JupiterSettings
from taos.venues.base import OrderRequest, VenueBackoffError, VenueError
from taos.venues.solana_codec import AccountState, SolanaRpcError, TokenAccount
from taos.venues.solana_dex import LiveDexSettings, SolanaDexVenue
from taos.venues.solana_swaps import SwapFee, SwapStore
from taos.venues.solana_wallet import ata_address
from tests.integration.venues.solana_live_fakes import (
    JUP_MINT,
    LAST_VALID,
    T0,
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
TOKENS = {
    "SOL": Token("SOL", SOL_MINT, 9, "SOL/USDT"),
    "USDC": Token("USDC", USDC_MINT, 6),
    "JUP": Token("JUP", JUP_MINT, 6, "JUP/USDT"),
}
FAILED = Effect(0, 0, err={"InstructionError": [3, {"Custom": 6001}]})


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
        self.store = SwapStore(conn, "jup", clock=self.clock)
        self.venue = SolanaDexVenue(
            "jup", source=self.source, builder=self.builder, signer=self.signer,
            rpc=self.chain, store=self.store, clock=self.clock,
            settings=LiveDexSettings(swaps_enabled=True, slippage_bps=50,
                                     emergency_slippage_pct=D(3)),
            notify=self.alerts.append,
        )  # fmt: skip

    def since(self) -> object:
        return self.clock() - timedelta(minutes=5)


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    connection = db.open_database(tmp_path / "trades.db", "trades")
    yield Rig(connection)
    connection.close()


def _buy(cid: str = "c1", symbol: str = "SOL/USDC") -> OrderRequest:
    return OrderRequest(cid, symbol, "buy", "market", D("0.1"))


def _fills(rig: Rig) -> int:
    return len(rig.venue.fetch_fills(rig.clock() - timedelta(minutes=5)))


# --- 1. saldo: satu panggilan RPC ----------------------------------------------------------


def test_balances_use_one_rpc_call_for_all_tokens(rig: Rig) -> None:
    rig.chain.jup_units = 2_500_000

    balances = rig.venue.balances()

    assert len(rig.chain.account_calls) == 1
    assert rig.chain.account_calls[0][0] == WALLET
    usdc_ata = ata_address(WALLET, USDC_MINT, signer_schema.TOKEN)
    assert usdc_ata in rig.chain.account_calls[0]
    assert {s: b.total for s, b in balances.items()} == {
        "SOL": D("2"), "USDC": D("100"), "JUP": D("2.5"),
    }  # fmt: skip
    assert all(isinstance(b.total, Decimal) for b in balances.values())


def test_missing_token_account_is_a_zero_balance(rig: Rig) -> None:
    assert rig.venue.balances()["JUP"].total == 0  # ATA JUP belum ada


def test_wrapped_sol_in_the_wallet_ata_counts_as_sol(rig: Rig) -> None:
    rig.chain.wsol_units = 500_000_001

    assert rig.venue.balances()["SOL"].total == D("2.500000001")


def test_token_account_not_owned_by_the_wallet_is_refused(rig: Rig) -> None:
    address = ata_address(WALLET, USDC_MINT, signer_schema.TOKEN)
    rig.chain.bad_ata = AccountState(address, 2_039_280, signer_schema.TOKEN,
                                     TokenAccount(address, USDC_MINT, 1, 6),
                                     "HS8qau2Mbg6pGDmGuYrz7dmmCE7mUXLCgjDve5p8UvTJ")  # fmt: skip

    with pytest.raises(VenueError, match="does not match"):
        rig.venue.balances()


# --- 2. fee transaksi FAILED ---------------------------------------------------------------


def test_failed_swap_records_its_network_fee(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    rig.chain.next_effect = FAILED

    with caplog.at_level(logging.WARNING, logger="taos.venues.solana"):
        ack = rig.venue.place(_buy())

    assert not ack.accepted
    row = rig.store.get("c1")
    assert row is not None
    assert row.status == "failed"
    assert row.fill is None
    assert row.failed_fee == SwapFee(D("0.000025000"), "SOL")
    assert row.fee_lamports == 25_000  # dari meta transaksi (B56)
    assert rig.venue.unbooked_fees() == {"SOL": D("0.000025000")}  # OMS belum membukukan
    assert _fills(rig) == 0  # tidak ada fill palsu untuk OMS
    assert any("burned" in r.getMessage() and "c1" in r.getMessage() for r in caplog.records)


def test_failed_swap_fee_is_stored_in_sol_and_valued_when_reported(rig: Rig) -> None:
    rig.chain.next_effect = FAILED

    rig.venue.place(_buy(symbol="JUP/USDC"))

    row = rig.store.get("c1")
    assert row is not None
    assert row.failed_fee == SwapFee(D("0.000025000"), "SOL")  # nilai ke quote saat dilaporkan
    (event,) = rig.venue.fetch_tx_fees(rig.since())  # type: ignore[arg-type]
    assert event.amount == D("0.002000")  # 25000 lamport x 80, ke atas


def test_failed_swap_fee_without_sol_price_stays_in_sol(rig: Rig) -> None:
    rig.reference.sol = None
    rig.chain.next_effect = FAILED

    rig.venue.place(_buy(symbol="JUP/USDC"))

    row = rig.store.get("c1")
    assert row is not None
    assert row.status == "failed"  # fee tak bisa dinilai tidak menahan status gagal
    assert row.failed_fee == SwapFee(D("0.000025000"), "SOL")


def test_failed_swap_with_unreadable_transaction_still_ends(rig: Rig) -> None:
    rig.chain.next_effect = FAILED
    rig.chain.tx_error = SolanaRpcError("getTransaction failed", transient=False)

    rig.venue.place(_buy())

    row = rig.store.get("c1")
    assert row is not None
    assert row.status == "failed"
    assert row.failed_fee is None
    assert row.fee_lamports is None  # dibaca ulang tiap sinkron (B56)
    assert "fee unread" in row.reason


# --- 3. cek ulang finalized ----------------------------------------------------------------


def test_fill_is_marked_finalized_once_seen_at_finalized(rig: Rig) -> None:
    rig.venue.place(_buy())
    row = rig.store.get("c1")
    assert row is not None
    assert row.finality == "unchecked"

    assert _fills(rig) == 1

    assert rig.store.get("c1").finality == "finalized"  # type: ignore[union-attr]
    assert rig.alerts == []


def test_not_yet_finalized_waits_without_alerting(rig: Rig) -> None:
    rig.venue.place(_buy())
    rig.chain.unfinalized.add(sig(1))
    rig.chain.current_slot = 501 + 10

    assert _fills(rig) == 1

    assert rig.store.get("c1").finality == "unchecked"  # type: ignore[union-attr]
    assert rig.alerts == []


def test_fill_dropped_by_a_fork_is_flagged_and_alerted_once(rig: Rig) -> None:
    rig.venue.place(_buy())
    rig.chain.unfinalized.add(sig(1))  # confirmed tetapi tidak pernah finalized
    rig.chain.current_slot = 501 + 151

    assert _fills(rig) == 1  # fill tetap dilaporkan: journal tidak diubah diam-diam
    _fills(rig)

    row = rig.store.get("c1")
    assert row is not None
    assert row.finality == "suspect"
    assert row.status == "confirmed"
    assert len(rig.alerts) == 1
    assert "c1" in rig.alerts[0]
    assert "finalized" in rig.alerts[0]
    assert "NOT changed" in rig.alerts[0]


def test_fill_finalized_with_an_error_is_flagged(rig: Rig) -> None:
    rig.venue.place(_buy())
    landed = rig.chain.landed[sig(1)]
    meta = landed["meta"]
    assert isinstance(meta, dict)
    meta["err"] = {"InstructionError": [3, {"Custom": 1}]}

    _fills(rig)

    assert rig.store.get("c1").finality == "suspect"  # type: ignore[union-attr]
    assert len(rig.alerts) == 1


def test_finality_rpc_error_never_breaks_fetch_fills(rig: Rig) -> None:
    rig.venue.place(_buy())
    rig.chain.tx_error = SolanaRpcError("busy", transient=True)

    assert _fills(rig) == 1
    assert rig.store.get("c1").finality == "unchecked"  # type: ignore[union-attr]


# --- PR #142: penolakan kirim insufficient_funds ---------------------------------------------


def test_insufficient_funds_send_keeps_the_order_pending_and_tells_the_operator(rig: Rig) -> None:
    rig.chain.send_mode = "rejected_funds"
    started = rig.clock()

    ack = rig.venue.place(_buy())

    assert ack.accepted
    assert ack.status == "SUBMITTED"
    assert "insufficient_funds" in ack.reason
    assert rig.clock() - started < timedelta(seconds=5)  # tidak menunggu confirm_timeout
    assert len(rig.alerts) == 1
    assert "insufficient_funds" in rig.alerts[0]
    assert "fund the wallet" in rig.alerts[0]
    with pytest.raises(VenueBackoffError):
        rig.venue.place(_buy("c2"))  # tidak ada swap kedua sebelum blockhash kedaluwarsa
    assert rig.chain.sent == [sig(1)]

    rig.chain.height = LAST_VALID + 100
    expired = rig.venue.get_order("c1")

    assert expired is not None
    assert expired.status == "EXPIRED"
    row = rig.store.get("c1")
    assert row is not None
    assert "insufficient_funds" in row.reason
    assert "expired" in row.reason
