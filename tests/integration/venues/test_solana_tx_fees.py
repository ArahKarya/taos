"""B56: venue Solana live melaporkan fee transaksi swap yang mendarat GAGAL ke OMS.

Fee = `meta.fee` (lamport) transaksi itu, tidak pernah perkiraan. Nilai dalam token quote memakai
sumber harga yang sama dengan fill sukses: base SOL dinilai di harga pasar Jupiter simbol itu
(seperti fee SOL fill yang dinilai OMS di harga fill), base lain dengan `sol_price` (seperti
konversi fee fill). Tanpa harga / tanpa meta: event tetap dilaporkan TANPA nilai (bukan nol).
Transaksi yang tidak pernah mendarat (EXPIRED) atau ditolak sebelum kirim tidak dilaporkan.
"""

from collections.abc import Iterator
from datetime import timedelta
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

import pytest

from taos.journal import db
from taos.venues.base import TxFeeEvent, TxFeeVenue
from taos.venues.solana_codec import SolanaRpcError
from taos.venues.solana_dex import LiveDexSettings, SolanaDexVenue
from taos.venues.solana_tx_fees import READ_SKIP_AFTER
from tests.integration.venues.solana_live_fakes import LAST_VALID, TX_FEE, sig
from tests.integration.venues.test_solana_dex_leftovers import FAILED, Rig, _buy

D = Decimal


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    connection = db.open_database(tmp_path / "trades.db", "trades")
    yield Rig(connection)
    connection.close()


def _fees(rig: Rig) -> list[TxFeeEvent]:
    return list(rig.venue.fetch_tx_fees(rig.clock() - timedelta(days=1)))


def test_live_venue_reports_tx_fees() -> None:
    from taos.venues.solana_dex import SolanaDexVenue  # noqa: PLC0415

    assert issubclass(SolanaDexVenue, TxFeeVenue)


def test_failed_swap_fee_comes_from_meta_and_is_valued_at_the_pair_price(rig: Rig) -> None:
    rig.chain.next_effect = FAILED
    rig.venue.place(_buy())
    quote = rig.source.cached_quote("SOL/USDC")
    assert quote is not None

    (event,) = rig.venue.fetch_tx_fees(rig.clock() - timedelta(minutes=5))

    expected = (D(TX_FEE) / D(10**9) * quote.mid).quantize(D("0.000001"), rounding=ROUND_CEILING)
    assert (event.tx_id, event.client_order_id, event.symbol) == (sig(1), "c1", "SOL/USDC")
    assert (event.native_units, event.native_asset) == (TX_FEE, "SOL")
    assert event.amount == expected
    assert event.venue == "jup"
    row = rig.store.get("c1")
    assert row is not None
    assert row.fee_lamports == TX_FEE  # dibaca di finalized saat dilaporkan (review M3)


def test_failed_swap_fee_of_another_base_uses_the_sol_price_like_fills(rig: Rig) -> None:
    rig.chain.next_effect = FAILED
    rig.venue.place(_buy(symbol="JUP/USDC"))

    (event,) = _fees(rig)

    assert event.amount == D("0.002000")  # 25000 lamport x 80, ke atas ke unit USDC
    assert event.native_units == TX_FEE


def test_without_a_cached_sol_price_the_fee_is_unpriced_until_the_feed_warms_it(
    rig: Rig,
) -> None:
    rig.chain.next_effect = FAILED
    rig.venue.place(_buy(symbol="JUP/USDC"))
    rig.reference.sol = None
    rig.clock.advance(2 * 3600)  # harga SOL ter-cache (dari jalur feed) kedaluwarsa

    (unpriced,) = _fees(rig)
    rig.reference.sol = D(80)
    (still,) = _fees(rig)  # tanpa jaringan di bawah lock OMS: cache masih kosong
    rig.source.quote("JUP/USDC")  # jalur feed (di luar lock) menghangatkan harga SOL
    (priced,) = _fees(rig)

    assert (unpriced.native_units, unpriced.amount) == (TX_FEE, None)
    assert still.amount is None
    assert priced.amount == D("0.002000")


def test_unreadable_failed_transaction_is_reported_unread_and_read_later(rig: Rig) -> None:
    rig.chain.next_effect = FAILED
    rig.chain.tx_error = SolanaRpcError("getTransaction failed", transient=False)
    rig.venue.place(_buy())

    (unread,) = _fees(rig)
    rig.chain.tx_error = None
    (read,) = _fees(rig)

    assert (unread.native_units, unread.amount) == (None, None)
    assert read.native_units == TX_FEE
    assert read.amount is not None
    row = rig.store.get("c1")
    assert row is not None
    assert row.fee_lamports == TX_FEE  # disimpan: tidak dibaca ulang lagi


def test_transient_rpc_error_keeps_the_fee_unread_without_raising(rig: Rig) -> None:
    rig.chain.next_effect = FAILED
    rig.chain.tx_error = SolanaRpcError("getTransaction failed", transient=False)
    rig.venue.place(_buy())
    rig.chain.tx_error = SolanaRpcError("busy", transient=True)

    (event,) = _fees(rig)

    assert (event.native_units, event.amount) == (None, None)


def test_never_landed_swap_reports_no_fee(rig: Rig) -> None:
    rig.chain.land_on_send = False
    rig.venue.place(_buy())
    rig.chain.height = LAST_VALID + 100
    rig.chain.held.clear()  # tidak pernah mendarat

    order = rig.venue.get_order("c1")

    assert order is not None
    assert order.status == "EXPIRED"
    assert _fees(rig) == []


def test_rejected_and_confirmed_swaps_report_no_fee(rig: Rig) -> None:
    rig.signer.reject = "policy"
    rig.venue.place(_buy("c1"))
    rig.signer.reject = None
    rig.venue.place(_buy("c2"))

    assert rig.store.get("c1").status == "rejected"  # type: ignore[union-attr]
    assert rig.store.get("c2").status == "confirmed"  # type: ignore[union-attr]
    assert _fees(rig) == []


def test_old_failed_swaps_are_outside_since(rig: Rig) -> None:
    rig.chain.next_effect = FAILED
    rig.venue.place(_buy())

    assert rig.venue.fetch_tx_fees(rig.clock() + timedelta(seconds=1)) == ()


def test_failed_swap_from_before_the_migration_is_not_reported(rig: Rig) -> None:
    rig.chain.next_effect = FAILED
    rig.venue.place(_buy())
    rig.store._conn.execute("UPDATE solana_swaps SET fee_tracked = 0")  # pyright: ignore[reportPrivateUsage]

    assert _fees(rig) == []


def test_fee_value_in_a_sol_quoted_pair_needs_no_price() -> None:
    from taos.domain.onchain import Token  # noqa: PLC0415
    from taos.venues.solana_tx_fees import fee_value  # noqa: PLC0415
    from tests.integration.venues.solana_live_fakes import JUP_MINT  # noqa: PLC0415
    from tests.unit.marketdata.jupiter_fake import SOL_MINT  # noqa: PLC0415

    class Source:
        quote: object = None

        def pair(self, symbol: str) -> tuple[Token, Token]:
            sol, jup = Token("SOL", SOL_MINT, 9), Token("JUP", JUP_MINT, 6)
            return (jup, sol) if symbol == "JUP/SOL" else (sol, jup)

        def cached_quote(self, symbol: str) -> None:
            return None

        def cached_sol_price(self) -> Decimal | None:
            raise AssertionError("not needed")

    assert fee_value(Source(), "JUP/SOL", TX_FEE) == D("0.000025000")
    assert fee_value(Source(), "SOL/JUP", TX_FEE) is None  # tanpa quote segar: tidak ditebak


# --- review #2: M1-M3, H1b, H1d, H2, LOW ---------------------------------------------------


def _meta(rig: Rig, signature: str) -> dict[str, object]:
    meta = rig.chain.landed[signature]["meta"]
    assert isinstance(meta, dict)
    return meta  # type: ignore[return-value]


def test_fee_is_read_at_finalized_only(rig: Rig) -> None:
    """M3: FAILED di confirmed bisa saja di fork; nilai baru dilaporkan setelah finalized."""
    rig.chain.next_effect = FAILED
    rig.venue.place(_buy())
    rig.chain.unfinalized.add(sig(1))

    (pending,) = _fees(rig)
    row = rig.store.get("c1")
    rig.chain.unfinalized.clear()
    (final,) = _fees(rig)

    assert row is not None
    assert row.status == "failed"
    assert row.fee_lamports is None  # tidak dari confirmed
    assert (pending.native_units, pending.amount) == (None, None)
    assert final.native_units == TX_FEE
    assert final.amount is not None


@pytest.mark.parametrize("fee", [-1, 10**20, 50_000_001])
def test_implausible_meta_fee_is_never_stored_and_alerts(rig: Rig, fee: int) -> None:
    """M1: di luar 0..MAX_FEE_LAMPORTS = tak terbaca + peringatan; swap tetap selesai FAILED."""
    rig.chain.land_on_send = False
    rig.venue.place(_buy())
    rig.chain.land(sig(1), FAILED)
    _meta(rig, sig(1))["fee"] = fee

    order = rig.venue.get_order("c1")
    (event,) = _fees(rig)
    _fees(rig)

    assert order is not None
    assert order.status == "EXPIRED"  # FAILED -> EXPIRED untuk OMS, tidak macet di pending
    row = rig.store.get("c1")
    assert row is not None
    assert (row.status, row.fee_lamports) == ("failed", None)
    assert (event.native_units, event.amount) == (None, None)
    implausible = [a for a in rig.alerts if "implausible" in a]
    assert len(implausible) == 1
    assert sig(1) in implausible[0]


def test_zero_fee_is_reported_as_zero_not_skipped(rig: Rig) -> None:
    """H2: fee payer bukan wallet (atau fee 0) -> event 0/0 agar baris tertunda ditutup."""
    rig.chain.next_effect = FAILED
    rig.venue.place(_buy())
    _meta(rig, sig(1))["fee"] = 0
    rig.chain.landed[sig(1)]["transaction"]  # transaksi tetap terbaca

    (event,) = _fees(rig)

    assert (event.native_units, event.amount) == (0, D(0))


@pytest.mark.parametrize("price", [D(0), D(-80), None])
def test_non_positive_or_missing_price_is_no_price(price: Decimal | None) -> None:
    """M2: harga <= 0 tidak pernah menilai fee."""
    from taos.domain.onchain import Token  # noqa: PLC0415
    from taos.venues.solana_tx_fees import fee_value  # noqa: PLC0415
    from tests.integration.venues.solana_live_fakes import JUP_MINT, USDC_MINT  # noqa: PLC0415

    class Source:
        def pair(self, symbol: str) -> tuple[Token, Token]:
            return Token("JUP", JUP_MINT, 6), Token("USDC", USDC_MINT, 6)

        def cached_quote(self, symbol: str) -> None:
            raise AssertionError("not used for a non-SOL base")

        def cached_sol_price(self) -> Decimal | None:
            return price

    assert fee_value(Source(), "JUP/USDC", TX_FEE) is None
    assert fee_value(Source(), "JUP/USDC", 0) == 0  # fee 0 tidak butuh harga


def test_pricing_never_calls_the_network(rig: Rig) -> None:
    """M2: di bawah lock OMS hanya cache; panggilan acuan = gagal test."""
    rig.chain.next_effect = FAILED
    rig.venue.place(_buy(symbol="JUP/USDC"))

    def boom(symbol: str) -> object:
        raise AssertionError(f"network call for {symbol} under the OMS lock")

    rig.reference.quote = boom  # type: ignore[method-assign]

    (event,) = _fees(rig)

    assert event.amount == D("0.002000")  # dari cache yang dihangatkan jalur feed


def test_booked_fee_is_not_read_or_priced_again(rig: Rig) -> None:
    rig.chain.next_effect = FAILED
    rig.venue.place(_buy())
    rig.store._conn.execute(  # pyright: ignore[reportPrivateUsage]
        "INSERT INTO tx_fees (venue, tx_id, symbol, native_units, native_asset, amount, at,"
        " recorded_at, booked_at) VALUES ('jup', ?, 'SOL/USDC', '0', 'SOL', '0', 't', 't', 't')",
        (sig(1),),
    )
    reads = len(rig.chain.finalized_calls)

    assert _fees(rig) == []
    assert len(rig.chain.finalized_calls) == reads


def test_fee_pending_too_long_alerts_once_per_signature(rig: Rig) -> None:
    """H1b: sekali per signature, tahan restart (penanda di tabel)."""
    rig.chain.next_effect = FAILED
    rig.venue.place(_buy())
    rig.chain.unfinalized.add(sig(1))
    _fees(rig)
    assert rig.alerts == []

    rig.clock.advance(11 * 60)
    _fees(rig)
    _fees(rig)
    restarted = SolanaDexVenue(
        "jup", source=rig.source, builder=rig.builder, signer=rig.signer, rpc=rig.chain,
        store=rig.store, clock=rig.clock,
        settings=LiveDexSettings(swaps_enabled=True, slippage_bps=50,
                                 emergency_slippage_pct=D(3)),
        notify=rig.alerts.append,
    )  # fmt: skip
    restarted.fetch_tx_fees(rig.clock() - timedelta(hours=1))

    pending = [a for a in rig.alerts if "pending" in a]
    assert len(pending) == 1
    assert sig(1) in pending[0]
    assert "taos dex waive-fee" in pending[0]


def test_one_unreadable_row_does_not_hide_newer_ones(rig: Rig) -> None:
    """H1d: setelah K kegagalan beruntun, baris itu dilewati di sinkron itu (tetap tertunda)."""
    rig.chain.next_effect = FAILED
    rig.venue.place(_buy("c1"))
    rig.chain.next_effect = FAILED
    rig.venue.place(_buy("c2", symbol="JUP/USDC"))
    real = rig.chain.get_transaction

    def flaky(signature: str, commitment: object = None) -> object:
        if signature == sig(1):
            raise SolanaRpcError("node lagging on this slot", transient=True)
        return real(signature, commitment)  # type: ignore[arg-type]

    rig.chain.get_transaction = flaky  # type: ignore[method-assign]
    first = {e.client_order_id: e.native_units for e in _fees(rig)}
    for _ in range(READ_SKIP_AFTER - 1):
        _fees(rig)
    later = {e.client_order_id: e.native_units for e in _fees(rig)}

    assert first == {"c1": None, "c2": None}  # transient pertama: batch berhenti
    assert later == {"c1": None, "c2": TX_FEE}
