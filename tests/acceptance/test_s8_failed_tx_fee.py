"""B56 end-to-end: swap Solana live yang mendarat GAGAL membebankan fee jaringan ke PnL journal
lewat jalur OMS, sekali saja (lintas sinkron, restart, dan `taos dex resolve`)."""

from decimal import Decimal

from taos.dex_ops import resolve_swap
from taos.oms.tx_fees import pending_tx_fees
from taos.runtime import TradingRuntime
from tests.acceptance.test_s8_dex import SYMBOL, LiveRig, _intent
from tests.integration.venues.solana_live_fakes import LAST_VALID, TX_FEE, Effect, sig

D = Decimal
FAILED = Effect(0, 0, err={"InstructionError": [3, {"Custom": 6001}]})


def _booked(runtime: TradingRuntime) -> list[tuple[str, str, str]]:
    rows = runtime.connection.execute(
        "SELECT tx_id, native_units, amount FROM tx_fees WHERE booked_at IS NOT NULL"
    ).fetchall()
    return [(str(a), str(b), str(c)) for a, b, c in rows]


def _realized(runtime: TradingRuntime) -> Decimal:
    return runtime.oms.journal.realized_total("jup")


def test_failed_swap_fee_reaches_realized_pnl_and_equity_once() -> None:
    rig = LiveRig()
    runtime = rig.runtime()
    try:
        equity_before = runtime.oms.snapshot().equity
        rig.chain.next_effect = FAILED
        result = runtime.oms.submit(_intent(rig.clock))
        assert not result.accepted  # swap tidak terjadi (mendarat dengan error)
        runtime.oms.sync()
        runtime.oms.sync()

        ((tx_id, units, amount),) = _booked(runtime)
        assert (tx_id, units) == (sig(1), str(TX_FEE))
        fee = D(amount)
        assert fee > 0
        assert _realized(runtime) == -fee
        position = runtime.oms.journal.position("jup", SYMBOL)
        assert position is not None
        assert position.qty == 0
        assert runtime.oms.snapshot().equity == equity_before - fee
    finally:
        runtime.close()

    restarted = rig.runtime()  # restart: rekonsiliasi saat start menyinkronkan lagi
    try:
        restarted.oms.sync()
        assert len(_booked(restarted)) == 1
        assert _realized(restarted) == -fee
    finally:
        restarted.close()


def test_failed_swap_resolved_by_the_operator_is_booked_once_on_restart() -> None:
    rig = LiveRig()
    runtime = rig.runtime()
    try:
        rig.chain.send_mode, rig.chain.land_on_send = "uncertain", False
        result = runtime.oms.submit(_intent(rig.clock))
        assert result.accepted, result.reason
        cid = result.client_order_id
        assert cid is not None
    finally:
        runtime.close()
    rig.chain.land(sig(1), FAILED)  # mendarat dengan error saat taos run berhenti
    rig.chain.height = LAST_VALID + 100

    note = resolve_swap("jlive", cid, as_="failed", yes=True, rpc=rig.chain)
    assert "err=" in note

    restarted = rig.runtime()
    try:
        restarted.oms.sync()
        restarted.oms.sync()
        ((tx_id, units, _amount),) = _booked(restarted)
        assert (tx_id, units) == (sig(1), str(TX_FEE))
        assert _realized(restarted) < 0
        assert pending_tx_fees(restarted.connection, "jup") == 0
    finally:
        restarted.close()


def test_never_landed_swap_books_nothing() -> None:
    rig = LiveRig()
    runtime = rig.runtime()
    try:
        rig.chain.land_on_send = False
        rig.chain.send_mode = "uncertain"
        result = runtime.oms.submit(_intent(rig.clock))
        assert result.accepted, result.reason
        rig.chain.held.clear()  # tidak pernah mendarat
        rig.chain.height = LAST_VALID + 100
        runtime.oms.sync()
        runtime.oms.sync()

        assert runtime.connection.execute("SELECT COUNT(*) FROM tx_fees").fetchone()[0] == 0
        assert _realized(runtime) == 0
    finally:
        runtime.close()


def test_fee_is_booked_only_once_the_failed_transaction_is_finalized() -> None:
    """Review M3: FAILED di confirmed -> tertunda; finalized -> sekali; fork -> tidak pernah."""
    rig = LiveRig()
    runtime = rig.runtime()
    try:
        rig.chain.next_effect = FAILED
        rig.chain.on_send = rig.chain.unfinalized.add  # mendarat di confirmed, belum final
        runtime.oms.submit(_intent(rig.clock))
        runtime.oms.sync()
        runtime.oms.sync()
        assert _booked(runtime) == []
        assert pending_tx_fees(runtime.connection, "jup") == 1
        assert _realized(runtime) == 0

        rig.chain.unfinalized.clear()
        runtime.oms.sync()
        runtime.oms.sync()

        assert len(_booked(runtime)) == 1
        assert pending_tx_fees(runtime.connection, "jup") == 0
    finally:
        runtime.close()


def test_failed_transaction_dropped_by_a_fork_books_nothing() -> None:
    rig = LiveRig()
    runtime = rig.runtime()
    try:
        rig.chain.next_effect = FAILED
        rig.chain.on_send = rig.chain.unfinalized.add  # tidak pernah final (fork dibuang)
        runtime.oms.submit(_intent(rig.clock))
        for _ in range(6):
            rig.clock.advance(60)
            runtime.oms.sync()

        assert _booked(runtime) == []
        assert _realized(runtime) == 0
        assert pending_tx_fees(runtime.connection, "jup") == 1  # tertahan: operator diberi tahu
    finally:
        runtime.close()
