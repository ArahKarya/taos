"""F4-4 (#70): notifikasi FR-GW-05 dari journal, notify_level, ringkasan harian."""

import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from taos.config.profile import ProfilePaths, init_profile
from taos.config.schema import TaosConfig
from taos.domain.types import OrderIntent
from taos.gateway.notifier import Notifier
from taos.gateway.outbox import Outbox, enqueue, transaction
from taos.gateway.telegram import TelegramError
from taos.journal import db
from taos.oms.journal import WIB
from taos.runtime import TradingRuntime, build_paper_runtime
from tests.integration.test_operator import FakeSource

D = Decimal
SYMBOL = "BTC/USDT"
OPERATOR = 42


class Sink:
    """Membaca antrian outbox di state.db untuk operator (baris setelah sink dipasang)."""

    def __init__(self) -> None:
        self._db: Path | None = None
        self._after = 0

    def bind(self, paths: ProfilePaths) -> None:
        if self._db is not None:
            return  # sink yang sama dipakai lagi setelah restart: tetap dari titik awal
        self._db = paths.state_db
        with closing(db.open_database(paths.state_db, "state")) as conn:
            self._after = int(
                conn.execute("SELECT COALESCE(MAX(id), 0) FROM notify_outbox").fetchone()[0]
            )

    @property
    def texts(self) -> list[str]:
        assert self._db is not None
        with closing(db.open_database(self._db, "state")) as conn:
            rows = conn.execute(
                "SELECT text FROM notify_outbox WHERE chat_id = ? AND id > ? ORDER BY id",
                (OPERATOR, self._after),
            ).fetchall()
        return [str(r[0]) for r in rows]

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
    sink.bind(rt.paths)
    kwargs: dict[str, object] = {}
    if clock is not None:
        kwargs["clock"] = clock
    return Notifier(
        rt.paths,
        config,
        venues=("paper",),
        budget=budget,
        interval_s=0,
        **kwargs,  # type: ignore[arg-type]
    )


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


def test_unchanged_mismatch_is_not_repeated_every_minute(runtime: TradingRuntime) -> None:
    sink = Sink()
    notifier = _notifier(runtime, sink, level="errors")
    journal = runtime.oms.journal
    diffs = [{"asset": "BTC", "journal": "0.1", "venue": "0"}]

    for _ in range(3):
        journal.record_reconciliation("paper", "mismatch", diffs, [])
        notifier.tick()
    journal.record_reconciliation("paper", "ok", [], [])
    notifier.tick()

    text = sink.joined()
    assert text.count("mismatch on paper") == 1
    assert "matches again" in text


def test_other_venues_history_is_ignored(runtime: TradingRuntime) -> None:
    sink = Sink()
    notifier = _notifier(runtime, sink, level="errors")

    runtime.oms.journal.record_reconciliation("old-venue", "mismatch", [{"a": "1"}], [])
    notifier.tick()

    assert sink.texts == []


def test_no_stale_alarm_right_after_a_long_downtime(runtime: TradingRuntime) -> None:
    """Restart setelah mati > 10 menit: loop rekonsiliasi belum sempat jalan (review #81, M5)."""
    runtime.oms.journal.record_reconciliation("paper", "ok", [], [])
    now = [datetime.now(UTC) + timedelta(hours=2)]
    sink = Sink()
    notifier = _notifier(runtime, sink, level="errors", clock=lambda: now[0])

    notifier.tick()
    now[0] += timedelta(minutes=5)
    notifier.tick()

    assert "stale" not in sink.joined()


def test_failing_stage_does_not_lose_other_notices(
    runtime: TradingRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ringkasan harian gagal dibaca: notifikasi kill switch di tick yang sama tetap masuk antrian,
    dan ringkasannya dicoba lagi tick berikutnya (review #81, H1)."""
    import taos.gateway.notifier as notifier_module  # noqa: PLC0415

    now = [_wib_today_at(6, 0, days=1)]
    sink = Sink()
    notifier = _notifier(runtime, sink, clock=lambda: now[0])
    calls: list[int] = []
    real = notifier_module.build_digest

    def flaky(*args: object, **kwargs: object) -> str:
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(notifier_module, "build_digest", flaky)
    runtime.oms.killswitch.activate(mode="kill", trigger="R15", actor="system")
    now[0] = _wib_today_at(7, 0, days=1)
    notifier.tick()
    assert "Kill switch ON" in sink.joined()
    assert "Daily summary" not in sink.joined()

    notifier.tick()
    assert "Daily summary" in sink.joined()


def test_mismatch_survives_a_failed_commit(
    runtime: TradingRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Commit state.db gagal: baris dibaca ulang dan tidak dianggap duplikat (review #81 r2, M1)."""
    import taos.gateway.notifier as notifier_module  # noqa: PLC0415

    sink = Sink()
    notifier = _notifier(runtime, sink, level="errors")
    real = notifier_module.enqueue
    failed: list[int] = []

    def flaky(conn: sqlite3.Connection, recipients: object, texts: list[str], **kw: object) -> None:
        if any("mismatch" in t for t in texts) and not failed:
            failed.append(1)
            raise sqlite3.OperationalError("database is locked")
        real(conn, recipients, texts, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(notifier_module, "enqueue", flaky)
    runtime.oms.journal.record_reconciliation("paper", "mismatch", [{"asset": "BTC"}], [])
    notifier.tick()
    assert failed
    assert "mismatch" not in sink.joined()

    notifier.tick()
    assert "mismatch on paper" in sink.joined()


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
    def __init__(self, *, fail: dict[int, TelegramError] | None = None) -> None:
        self.sent: list[tuple[int, str]] = []
        self.fail = dict(fail or {})

    def __call__(self, chat_id: int, text: str) -> None:
        error = self.fail.pop(chat_id, None)
        if error is not None:
            raise error
        self.sent.append((chat_id, text))


def _outbox(paths: ProfilePaths, send: FakeSend, waits: list[float] | None = None) -> Outbox:
    sleep = waits.append if waits is not None else (lambda _s: None)
    return Outbox(paths.state_db, send, header="TAOS demo (paper)", sleep=sleep)


def _queue(
    paths: ProfilePaths, chats: tuple[int, ...], *texts: str, max_pending: int = 200
) -> None:
    with closing(db.open_database(paths.state_db, "state")) as conn, transaction(conn):
        enqueue(conn, chats, texts, max_pending=max_pending)


def test_outbox_batches_pending_notices_into_one_message() -> None:
    paths = _profile()
    send = FakeSend()
    _queue(paths, (1, 2), "first", "second")

    _outbox(paths, send).flush_once()

    assert [chat for chat, _ in send.sent] == [1, 2]
    text = send.sent[0][1]
    assert text.startswith("TAOS demo (paper)")
    assert "first" in text
    assert "second" in text


def test_outbox_survives_restart_until_delivered() -> None:
    """Telegram tak terjangkau lalu daemon restart: notifikasi tetap terkirim (review #81, M6)."""
    paths = _profile()
    _queue(paths, (1,), "kill switch on")
    down = FakeSend(fail={1: TelegramError("sendMessage: ConnectTimeout")})
    _outbox(paths, down).flush_once()

    up = FakeSend()
    outbox = _outbox(paths, up)
    outbox.flush_once()
    outbox.flush_once()

    assert len(up.sent) == 1
    assert "kill switch on" in up.sent[0][1]


def test_one_failing_recipient_does_not_duplicate_for_others() -> None:
    paths = _profile()
    _queue(paths, (1, 2), "kill switch on")
    send = FakeSend(fail={2: TelegramError("sendMessage: ConnectTimeout")})
    outbox = _outbox(paths, send)

    outbox.flush_once()
    outbox.flush_once()

    assert [chat for chat, _ in send.sent] == [1, 2]


def test_blocked_chat_is_discarded_without_blocking_others() -> None:
    paths = _profile()
    _queue(paths, (1, 2), "kill switch on")
    blocked = TelegramError("sendMessage: HTTP 403 Forbidden: bot was blocked", status=403)
    send = FakeSend(fail={1: blocked})
    outbox = _outbox(paths, send)

    outbox.flush_once()
    outbox.flush_once()

    assert [chat for chat, _ in send.sent] == [2]


def test_outbox_honours_retry_after_and_keeps_retrying() -> None:
    paths = _profile()
    _queue(paths, (1,), "kill switch on")
    waits: list[float] = []
    send = FakeSend()
    outbox = _outbox(paths, send, waits)
    for _ in range(8):  # jauh melewati batas percobaan lama (5): tidak pernah dibuang
        send.fail[1] = TelegramError("sendMessage: HTTP 429", status=429, retry_after_s=0)
        outbox.flush_once()
    send.fail[1] = TelegramError("sendMessage: HTTP 429", status=429, retry_after_s=37)
    outbox.flush_once()
    outbox.flush_once()

    assert 37 in waits
    assert max(waits) <= 60
    assert len(send.sent) == 1


def test_transient_failure_for_one_chat_does_not_delay_another() -> None:
    paths = _profile()
    _queue(paths, (1, 2), "kill switch on")
    waits: list[float] = []
    send = FakeSend(fail={1: TelegramError("sendMessage: ConnectTimeout")})

    _outbox(paths, send, waits).flush_once()

    assert [chat for chat, _ in send.sent] == [2]
    assert waits == [1]  # hanya jeda laju setelah kirim, bukan backoff


def test_other_400_errors_keep_the_queue() -> None:
    paths = _profile()
    _queue(paths, (1,), "kill switch on")
    send = FakeSend(fail={1: TelegramError("sendMessage: HTTP 400 Bad Request", status=400)})
    outbox = _outbox(paths, send)

    outbox.flush_once()
    outbox.flush_once()

    assert len(send.sent) == 1


def test_failed_commit_does_not_wedge_the_connection() -> None:
    paths = _profile()
    with closing(db.open_database(paths.state_db, "state")) as conn:
        with pytest.raises(sqlite3.IntegrityError), transaction(conn):
            conn.execute("INSERT INTO notify_dropped (chat_id, count) VALUES (1, -1)")
        assert not conn.in_transaction
        with transaction(conn):
            enqueue(conn, (1,), ["ok"])


def test_outbox_drops_oldest_when_full_and_says_so() -> None:
    paths = _profile()
    _queue(paths, (1,), *(f"n{i}" for i in range(5)), max_pending=3)
    send = FakeSend()

    _outbox(paths, send).flush_once()

    text = send.sent[0][1]
    assert "n0" not in text
    assert "n4" in text
    assert "2 older notification(s) dropped" in text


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


def test_taos_run_keeps_trading_when_notifications_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    """Notifier gagal dibuat (mis. state.db terkunci): daemon tetap jalan (review #81, M3)."""
    import taos.run as run_module  # noqa: PLC0415
    from tests.integration.gateway.fake_telegram import OPERATOR as TG_OPERATOR  # noqa: PLC0415
    from tests.integration.gateway.fake_telegram import TOKEN, FakeTelegram  # noqa: PLC0415

    def broken(*_args: object, **_kwargs: object) -> Notifier:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(run_module, "Notifier", broken)
    telegram = FakeTelegram()
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n"
        f"gateway:\n  telegram:\n    allowed_user_ids: [{TG_OPERATOR}]\n",
        encoding="utf-8",
    )
    paths.env.write_text(f"TELEGRAM_BOT_TOKEN={TOKEN}\n", encoding="utf-8")
    paths.env.chmod(0o600)
    stop = threading.Event()
    output: list[str] = []
    codes: list[int] = []
    thread = threading.Thread(target=lambda: codes.append(run_module.run_profile(
        run_module.RunOptions("demo", tick_interval_s=0.01), write=output.append, stop=stop,
        market_source=FakeSource(), telegram_client=telegram.client(),  # type: ignore[arg-type]
    )))  # fmt: skip
    thread.start()
    deadline = datetime.now(UTC) + timedelta(seconds=10)
    while datetime.now(UTC) < deadline and not any("TAOS run" in line for line in output):
        threading.Event().wait(0.05)
    stop.set()
    thread.join(15)

    assert codes == [0], output
    assert any("Telegram notifications off: OperationalError" in line for line in output)
    assert any("Telegram gateway on" in line for line in output)


def _notices(replies: list[str]) -> list[str]:
    """Pesan notifier (berheader), bukan balasan langsung perintah /kill."""
    return [r for r in replies if r.startswith("TAOS · demo · paper") and "Kill switch ON" in r]
