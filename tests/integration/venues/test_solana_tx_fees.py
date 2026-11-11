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
from tests.integration.venues.solana_live_fakes import LAST_VALID, TX_FEE, sig
from tests.integration.venues.test_solana_dex_leftovers import FAILED, Rig, _buy

D = Decimal


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    connection = db.open_database(tmp_path / "trades.db", "trades")
    yield Rig(connection)
    connection.close()


def _fees(rig: Rig) -> list[TxFeeEvent]:
    return list(rig.venue.fetch_tx_fees(rig.clock() - timedelta(minutes=5)))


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
    assert row.fee_lamports == TX_FEE


def test_failed_swap_fee_of_another_base_uses_the_sol_price_like_fills(rig: Rig) -> None:
    rig.chain.next_effect = FAILED
    rig.venue.place(_buy(symbol="JUP/USDC"))

    (event,) = _fees(rig)

    assert event.amount == D("0.002000")  # 25000 lamport x 80, ke atas ke unit USDC
    assert event.native_units == TX_FEE


def test_without_a_sol_price_the_fee_is_reported_unpriced_then_priced(rig: Rig) -> None:
    rig.reference.sol = None
    rig.chain.next_effect = FAILED
    rig.venue.place(_buy(symbol="JUP/USDC"))

    (unpriced,) = _fees(rig)
    rig.reference.sol = D(80)
    (priced,) = _fees(rig)

    assert (unpriced.native_units, unpriced.amount) == (TX_FEE, None)
    assert (priced.native_units, priced.amount) == (TX_FEE, D("0.002000"))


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

        def sol_price(self) -> Decimal:
            raise AssertionError("not needed")

    assert fee_value(Source(), "JUP/SOL", TX_FEE) == D("0.000025000")
    assert fee_value(Source(), "SOL/JUP", TX_FEE) is None  # tanpa quote segar: tidak ditebak
