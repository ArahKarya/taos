"""`taos run`: sinyal jujur ke operator, shutdown (FR-CLI-04) dan dead-man heartbeat (FR-SCH-06)."""

import threading
import time
from decimal import Decimal

import httpx

from taos.config.profile import ProfilePaths
from taos.domain.types import OrderIntent
from taos.run import RunOptions, run_profile
from taos.runtime import build_paper_runtime
from taos.shutdown import ShutdownWarning, cancel_entries, open_positions
from tests.integration.test_operator import FakeSource
from tests.integration.test_run import DUE, CrossSource, _position, _profile, _run_in_thread

D = Decimal
HB_URL = "https://hc.example.org/ping/s3cr3t-token"


def _configure(paths: ProfilePaths, extra: str) -> None:
    paths.config.write_text(paths.config.read_text(encoding="utf-8") + extra, encoding="utf-8")


def test_guardian_managed_positions_from_the_journal_are_warned() -> None:
    _profile(activate=False)
    runtime = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    sent: list[str] = []
    try:
        intent = OrderIntent(
            venue="paper", symbol="BTC/USDT", side="buy", type="market", qty=D("0.1"),
            attached_stop_loss=D(97),
        )  # fmt: skip
        assert runtime.oms.submit(intent).accepted
        runtime.oms.sync()
        # Venue tanpa stop native (DEX, Indodax): OMS mencatat stop_mode guardian.
        with runtime.oms.journal.transaction() as conn:
            conn.execute("UPDATE positions SET stop_mode = 'guardian' WHERE qty != '0'")
        warning = ShutdownWarning(lambda: open_positions(runtime.oms), notify=sent.append)
        warning.capture()
    finally:
        runtime.close()

    text = "\n".join(warning.lines)
    assert "BTC/USDT" in text
    assert "NOT active while TAOS is down" in text
    assert "keep their protective stops" not in text
    assert warning.lines[-1].startswith("Stopped. 1 position is unprotected")
    assert len(sent) == 1
    assert "BTC/USDT" in sent[0]


def test_native_stops_keep_the_reassuring_shutdown_line() -> None:
    paths = _profile()  # paper meniru Binance: stop native

    output, code = _run_in_thread(paths, market_source=CrossSource())

    assert code == 0, output
    assert _position(paths) is not None
    assert output[-1] == "Stopped. Open positions keep their protective stops at the venue."


def test_cancel_entries_cancels_resting_entries_but_not_stops() -> None:
    paths = _profile(activate=False)
    del paths
    runtime = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    try:
        intent = OrderIntent(
            venue="paper", symbol="BTC/USDT", side="buy", type="limit", qty=D("0.1"),
            limit_price=D(90), attached_stop_loss=D(85),
        )  # fmt: skip
        assert runtime.oms.submit(intent).accepted
        assert any(not r.reduce_only for r in runtime.oms.journal.active_orders("paper"))

        assert cancel_entries(runtime.oms) == 1

        assert [r for r in runtime.oms.journal.active_orders("paper") if not r.reduce_only] == []
    finally:
        runtime.close()


def test_daemon_pings_the_heartbeat_while_healthy() -> None:
    paths = _profile(activate=False)
    _configure(paths, f"heartbeat:\n  url: {HB_URL}\n  interval_s: 30\n")
    pings: list[str] = []
    client = httpx.Client(
        transport=httpx.MockTransport(lambda r: pings.append(str(r.url)) or httpx.Response(200))
    )
    stop = threading.Event()
    output: list[str] = []
    thread = threading.Thread(
        target=lambda: run_profile(
            RunOptions("demo", tick_interval_s=0.01), write=output.append, stop=stop,
            clock=lambda: DUE, market_source=CrossSource(), heartbeat_client=client,
        )
    )  # fmt: skip
    thread.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not pings:
        time.sleep(0.05)
    stop.set()
    thread.join(10)

    assert pings == [HB_URL], output
    text = "\n".join(output)
    assert "hc.example.org" in text
    assert "s3cr3t" not in text


def test_guardian_reports_its_last_completed_tick() -> None:
    _profile(activate=False)
    runtime = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    try:
        assert runtime.guardian.last_tick() is None
        runtime.start()
        deadline = time.monotonic() + 5
        while runtime.guardian.last_tick() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert runtime.guardian.last_tick() is not None
    finally:
        runtime.close()
