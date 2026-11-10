"""F4-4 (#70): notifikasi FR-GW-05 dari journal, notify_level, ringkasan harian."""

import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.config.profile import ProfilePaths, init_profile
from taos.config.schema import TaosConfig
from taos.domain.types import OrderIntent
from taos.gateway.notifier import Notifier
from taos.gateway.outbox import Outbox
from taos.gateway.telegram import TelegramError
from taos.oms.journal import WIB
from taos.runtime import TradingRuntime, build_paper_runtime
from tests.integration.test_operator import FakeSource

D = Decimal
SYMBOL = "BTC/USDT"
OPERATOR = 42


class Sink:
    """Pengganti Outbox: menampung teks yang lolos filter notify_level."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    def put(self, text: str) -> None:
        self.texts.append(text)

    def joined(self) -> str:
        return "\n".join(self.texts)


def _profile(level: str = "trades") -> ProfilePaths:
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n"
        f"gateway:\n  telegram:\n    allowed_user_ids: [{OPERATOR}]\n"
        f"    notify_level: {level}\n",
        encoding="utf-8",
    )
    return paths


@pytest.fixture
def runtime() -> Iterator[TradingRuntime]:
    _profile()
    rt = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    yield rt
    rt.close()


def _notifier(
    rt: TradingRuntime,
    sink: Sink,
    *,
    level: str = "trades",
    clock: Callable[[], datetime] | None = None,
    budget: Callable[[], str | None] | None = None,
) -> Notifier:
    config = TaosConfig.model_validate(
        {
            **rt.config.model_dump(mode="json"),
            "gateway": {"telegram": {"allowed_user_ids": [OPERATOR], "notify_level": level}},
        }
    )
    kwargs: dict[str, object] = {}
    if clock is not None:
        kwargs["clock"] = clock
    return Notifier(rt.paths, config, sink, budget=budget, interval_s=0, **kwargs)  # type: ignore[arg-type]


def _buy(rt: TradingRuntime, symbol: str = SYMBOL) -> bool:
    intent = OrderIntent(
        venue="paper", symbol=symbol, side="buy", type="market", qty=D("0.1"),
        attached_stop_loss=D(97),
    )  # fmt: skip
    accepted = rt.oms.submit(intent).accepted
    rt.oms.sync()
    return accepted


# --- event journal ------------------------------------------------------------------------


def test_fill_is_notified_at_trades_level(runtime: TradingRuntime) -> None:
    sink = Sink()
    notifier = _notifier(runtime, sink)
    notifier.tick()  # kursor awal: riwayat lama tidak dikirim ulang

    assert _buy(runtime)
    notifier.tick()

    text = sink.joined()
    assert "Filled" in text
    assert "buy 0.1 BTC/USDT" in text
    assert "Order sent" not in text  # hanya level all


def test_all_level_also_reports_sent_orders(runtime: TradingRuntime) -> None:
    sink = Sink()
    notifier = _notifier(runtime, sink, level="all")
    notifier.tick()

    _buy(runtime)
    notifier.tick()

    assert "Order sent" in sink.joined()


def test_errors_level_skips_fills_but_reports_kill_switch(runtime: TradingRuntime) -> None:
    sink = Sink()
    notifier = _notifier(runtime, sink, level="errors")
    notifier.tick()

    _buy(runtime)
    runtime.oms.killswitch.activate(mode="kill", trigger="R15", actor="system")
    notifier.tick()

    text = sink.joined()
    assert "Filled" not in text
    assert "Kill switch ON" in text
    assert "R15" in text


def test_none_level_is_silent(runtime: TradingRuntime) -> None:
    sink = Sink()
    notifier = _notifier(runtime, sink, level="none")
    notifier.tick()

    runtime.oms.killswitch.activate(mode="kill", trigger="R15", actor="system")
    notifier.tick()

    assert sink.texts == []


def test_risk_rejection_names_the_failed_check(runtime: TradingRuntime) -> None:
    sink = Sink()
    notifier = _notifier(runtime, sink)
    notifier.tick()

    assert not _buy(runtime, "ETH/USDT")  # tidak di allowlist
    notifier.tick()

    text = sink.joined()
    assert "Risk rejected" in text
    assert "R3" in text
    assert "ETH/USDT" in text


def test_first_start_after_summary_time_skips_yesterday(runtime: TradingRuntime) -> None:
    now = [_wib_today_at(9, 0, days=1)]
    sink = Sink()

    _notifier(runtime, sink, clock=lambda: now[0]).tick()

    assert "Daily summary" not in sink.joined()


def test_history_before_first_start_is_not_replayed(runtime: TradingRuntime) -> None:
    _buy(runtime)
    runtime.oms.killswitch.activate(mode="kill", trigger="R15", actor="system")
    sink = Sink()

    _notifier(runtime, sink).tick()

    assert sink.texts == []


def test_restart_resumes_from_saved_cursor(runtime: TradingRuntime) -> None:
    first = Sink()
    notifier = _notifier(runtime, first)
    notifier.tick()
    _buy(runtime)
    notifier.tick()
    notifier.close()

    # Saat notifier mati: event tetap tercatat dan dikirim setelah start lagi, tanpa duplikat.
    runtime.oms.killswitch.activate(mode="kill", trigger="R15", actor="system")
    second = Sink()
    _notifier(runtime, second).tick()

    assert "Filled" in first.joined()
    assert "Filled" not in second.joined()
    assert "Kill switch ON" in second.joined()


# --- kesehatan: rekonsiliasi, data basi, budget ------------------------------------------


def test_reconciliation_mismatch_is_reported(runtime: TradingRuntime) -> None:
    sink = Sink()
    notifier = _notifier(runtime, sink, level="errors")
    notifier.tick()

    diffs = [{"asset": "BTC", "journal": "0.1", "venue": "0"}]
    runtime.oms.journal.record_reconciliation("paper", "mismatch", diffs, [])
    notifier.tick()

    text = sink.joined()
    assert "Reconciliation mismatch on paper" in text
    assert "BTC" in text


def test_consecutive_venue_errors_are_reported_once_then_recovery(
    runtime: TradingRuntime,
) -> None:
    sink = Sink()
    notifier = _notifier(runtime, sink, level="errors")
    notifier.tick()

    journal = runtime.oms.journal
    for _ in range(2):
        journal.record_reconciliation("paper", "error", [{"error": "NetworkError"}], [])
    notifier.tick()
    assert sink.texts == []  # dua kali masih wajar (jaringan rumah)

    for _ in range(3):
        journal.record_reconciliation("paper", "error", [{"error": "NetworkError"}], [])
    notifier.tick()
    journal.record_reconciliation("paper", "ok", [], [])
    notifier.tick()

    text = sink.joined()
    assert text.count("failing") == 1
    assert "NetworkError" in text
    assert "recovered" in text


def test_stale_venue_data_is_reported_once(runtime: TradingRuntime) -> None:
    now = [datetime.now(UTC)]
    sink = Sink()
    notifier = _notifier(runtime, sink, level="errors", clock=lambda: now[0])
    notifier.tick()
    runtime.oms.journal.record_reconciliation("paper", "ok", [], [])

    now[0] += timedelta(minutes=11)
    notifier.tick()
    now[0] += timedelta(minutes=1)
    notifier.tick()

    assert sink.joined().count("stale") == 1


def test_llm_budget_exhausted_is_reported_once_per_day(runtime: TradingRuntime) -> None:
    sink = Sink()
    reason = "LLM budget for today is used up (5 of 5 USD)"
    notifier = _notifier(runtime, sink, level="errors", budget=lambda: reason)

    notifier.tick()
    notifier.tick()

    assert sink.joined().count("LLM budget") == 1


# --- ringkasan harian ---------------------------------------------------------------------


def _wib_today_at(hour: int, minute: int, days: int = 0) -> datetime:
    local = datetime.now(UTC) + WIB
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight + timedelta(days=days, hours=hour, minutes=minute) - WIB


def test_daily_summary_sent_once_at_seven_wib(runtime: TradingRuntime) -> None:
    _buy(runtime)  # hari ini; ringkasannya dikirim besok pagi
    now = [_wib_today_at(6, 59, days=1)]
    sink = Sink()
    notifier = _notifier(runtime, sink, clock=lambda: now[0])

    notifier.tick()
    assert "Daily summary" not in sink.joined()

    now[0] = _wib_today_at(7, 0, days=1)
    notifier.tick()
    notifier.tick()
    notifier.close()
    _notifier(runtime, sink, clock=lambda: now[0]).tick()  # restart: tidak dikirim ulang

    text = sink.joined()
    assert text.count("Daily summary") == 1
    assert "Fills: 1" in text
    assert "Kill switch: off" in text


def test_daily_summary_respects_errors_level(runtime: TradingRuntime) -> None:
    now = [_wib_today_at(6, 0, days=1)]
    sink = Sink()
    notifier = _notifier(runtime, sink, level="errors", clock=lambda: now[0])

    now[0] = _wib_today_at(7, 30, days=1)
    notifier.tick()

    assert "Daily summary" not in sink.joined()


# --- outbox -------------------------------------------------------------------------------


class FakeSend:
    def __init__(self, *, fail: int = 0) -> None:
        self.sent: list[tuple[int, str]] = []
        self.fail = fail

    def __call__(self, chat_id: int, text: str) -> None:
        if self.fail:
            self.fail -= 1
            raise TelegramError("sendMessage: ConnectTimeout")
        self.sent.append((chat_id, text))


def test_outbox_batches_pending_notices_into_one_message() -> None:
    send = FakeSend()
    outbox = Outbox(send, (1, 2), header="TAOS demo (paper)", sleep=lambda _s: None)

    outbox.put("first")
    outbox.put("second")
    outbox.flush_once()

    assert [chat for chat, _ in send.sent] == [1, 2]
    text = send.sent[0][1]
    assert text.startswith("TAOS demo (paper)")
    assert "first" in text
    assert "second" in text


def test_outbox_retries_after_send_failure() -> None:
    send = FakeSend(fail=1)
    outbox = Outbox(send, (1,), header="h", sleep=lambda _s: None)

    outbox.put("kill switch on")
    outbox.flush_once()  # gagal: tetap di antrian
    outbox.flush_once()

    assert len(send.sent) == 1


def test_outbox_drops_oldest_when_full_and_says_so() -> None:
    send = FakeSend()
    outbox = Outbox(send, (1,), header="h", max_pending=3, sleep=lambda _s: None)

    for i in range(5):
        outbox.put(f"n{i}")
    outbox.flush_once()

    text = send.sent[0][1]
    assert "n0" not in text
    assert "n4" in text
    assert "2 older notification(s) dropped" in text


def test_put_never_blocks_while_send_hangs() -> None:
    release = threading.Event()

    def hanging_send(_chat: int, _text: str) -> None:
        release.wait(5)

    outbox = Outbox(hanging_send, (1,), header="h")
    outbox.start()
    try:
        outbox.put("first")  # thread outbox tertahan di send
        started = datetime.now(UTC)
        for i in range(500):
            outbox.put(f"n{i}")
        assert datetime.now(UTC) - started < timedelta(seconds=1)
    finally:
        release.set()
        outbox.stop()


# --- perakitan di `taos run` --------------------------------------------------------------


def test_taos_run_sends_kill_switch_notification() -> None:
    from taos.run import RunOptions, run_profile  # noqa: PLC0415
    from tests.integration.gateway.fake_telegram import (  # noqa: PLC0415
        OPERATOR as TG_OPERATOR,
    )
    from tests.integration.gateway.fake_telegram import TOKEN, FakeTelegram  # noqa: PLC0415

    telegram = FakeTelegram()
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n"
        f"gateway:\n  telegram:\n    allowed_user_ids: [{TG_OPERATOR}]\n    poll_interval_s: 1\n",
        encoding="utf-8",
    )
    paths.env.write_text(f"TELEGRAM_BOT_TOKEN={TOKEN}\n", encoding="utf-8")
    paths.env.chmod(0o600)
    telegram.message("/kill")
    stop = threading.Event()
    output: list[str] = []
    thread = threading.Thread(target=lambda: run_profile(
        RunOptions("demo", tick_interval_s=0.01), write=output.append, stop=stop,
        market_source=FakeSource(), telegram_client=telegram.client(),  # type: ignore[arg-type]
    ))  # fmt: skip
    thread.start()
    try:
        deadline = datetime.now(UTC) + timedelta(seconds=15)
        while datetime.now(UTC) < deadline and not _notices(telegram.replies()):
            threading.Event().wait(0.05)
    finally:
        stop.set()
        thread.join(15)

    notices = _notices(telegram.replies())
    assert notices, (output, telegram.replies())
    assert "Kill switch ON" in notices[0]
    assert "by operator:telegram" in notices[0]


def _notices(replies: list[str]) -> list[str]:
    """Pesan notifier (berheader), bukan balasan langsung perintah /kill."""
    return [r for r in replies if r.startswith("TAOS · demo · paper") and "Kill switch ON" in r]
