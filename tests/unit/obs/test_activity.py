"""Cincin aktivitas daemon (Monitor Live): terbatas, murah, aman-gagal, tanpa teks bebas."""

import logging
import threading
from collections import deque
from decimal import Decimal

import pytest

from taos.obs import activity
from taos.obs.activity import MAX_RUNNING, RING_SIZE, Recorder, clean_event


def _events(rec: Recorder, after: int | None = None) -> list[dict[str, object]]:
    return rec.snapshot(after=after, limit=200)["events"]  # type: ignore[return-value]


def test_span_records_start_and_end_with_duration_and_running_list() -> None:
    rec = Recorder()
    span = rec.start("llm", "autopilot", model="cc/claude-sonnet-5-5", prompt_tokens=8404)
    running = rec.snapshot(after=None, limit=10)["running"]
    assert [(r["name"], r["seq"]) for r in running] == [("autopilot", 1)]  # type: ignore[index]

    rec.end(span, "ok", input_tokens=8410, output_tokens=212)

    events = _events(rec)
    assert [(e["phase"], e["kind"], e["name"]) for e in events] == [
        ("start", "llm", "autopilot"), ("end", "llm", "autopilot"),
    ]  # fmt: skip
    end = events[1]
    assert end["status"] == "ok"
    assert isinstance(end["duration_ms"], int)
    assert end["attrs"] == {"input_tokens": 8410, "output_tokens": 212}
    assert events[0]["attrs"] == {"model": "cc/claude-sonnet-5-5", "prompt_tokens": 8404}
    assert rec.snapshot(after=None, limit=10)["running"] == []


def test_ring_is_bounded_and_reports_a_gap() -> None:
    rec = Recorder(size=RING_SIZE)
    for i in range(RING_SIZE * 3):
        rec.point("data", "candles", "ok", count=i)

    snap = rec.snapshot(after=1, limit=200)
    assert len(rec) == RING_SIZE
    assert snap["gap"] is True
    first = snap["events"][0]  # type: ignore[index]
    assert first["seq"] == RING_SIZE * 2 + 1  # type: ignore[index]
    assert len(_events(rec)) == 200  # tanpa cursor: 200 terbaru


def test_running_list_is_bounded_too() -> None:
    rec = Recorder()
    for i in range(MAX_RUNNING + 10):
        rec.start("backtest", f"s{i}")

    running = rec.snapshot(after=None, limit=1)["running"]
    assert len(running) == MAX_RUNNING  # type: ignore[arg-type]
    assert running[-1]["name"] == f"s{MAX_RUNNING + 9}"  # type: ignore[index]


def test_cursor_returns_only_newer_events_oldest_first_and_more_flag() -> None:
    rec = Recorder()
    for i in range(5):
        rec.point("strategy", "ema-trend", "no_signal", count=i)

    snap = rec.snapshot(after=2, limit=2)
    assert [e["seq"] for e in snap["events"]] == [3, 4]  # type: ignore[index, union-attr]
    assert snap["more"] is True
    assert snap["last"] == 5
    assert rec.snapshot(after=5, limit=2)["events"] == []


def test_other_boot_resets_the_cursor() -> None:
    rec = Recorder()
    rec.point("data", "candles", "ok")
    rec.point("data", "candles", "ok")

    snap = rec.snapshot(after=2, limit=10, boot="deadbeef")
    assert snap["reset"] is True
    assert len(snap["events"]) == 2  # type: ignore[arg-type]
    assert rec.snapshot(after=2, limit=10, boot=rec.boot)["reset"] is False


FREE_TEXT = "SECRET PROMPT: buy everything now"


def test_free_text_and_unknown_attrs_never_enter_the_ring() -> None:
    rec = Recorder()
    rec.point("llm", FREE_TEXT, "ok")  # nama dengan spasi: ditolak
    # Kunci di luar allowlist dibuang walau nilainya berbentuk kode.
    rec.point("research", "web.read", FREE_TEXT, error=FREE_TEXT, prompt="PLANTED-token-1",
              api_key="k-123", items=3, model="m-1")  # fmt: skip
    rec.point("nonsense", "x", "ok")
    rec.point("data", "candles", "TOKEN-7f3a9")  # status mirip kode tetapi bukan kata kode

    events = _events(rec)
    assert len(events) == 2
    assert events[1]["status"] is None
    assert events[0]["name"] == "web.read"
    assert events[0]["status"] is None
    assert events[0]["attrs"] == {"items": 3, "model": "m-1"}
    assert FREE_TEXT not in repr(rec.snapshot(after=None, limit=200))


def test_decimal_values_are_sent_as_plain_strings() -> None:
    rec = Recorder()
    rec.point("order", "entry", "FILLED", qty=Decimal("0.00008"), symbol="BTC/USDT")

    assert _events(rec)[0]["attrs"] == {"qty": "0.00008", "symbol": "BTC/USDT"}


def test_clean_event_rejects_shapes_from_a_tampered_daemon() -> None:
    good = {"seq": 1, "span": 1, "phase": "point", "kind": "llm", "name": "chat",
            "at": "2026-11-14T09:30:00.000Z", "status": "ok", "duration_ms": None,
            "attrs": {"model": "m", "prompt": "hello world"}}  # fmt: skip
    cleaned = clean_event(good)
    assert cleaned is not None
    assert cleaned["attrs"] == {"model": "m"}
    assert clean_event({**good, "name": "two words"}) is None
    assert clean_event({**good, "kind": "shell"}) is None
    assert clean_event({**good, "seq": "1"}) is None
    assert clean_event("x") is None


def test_span_context_marks_errors_with_the_type_only_and_reraises() -> None:
    rec = Recorder()
    with pytest.raises(ValueError, match="private detail"), rec.span("scheduler", "daily-report"):
        raise ValueError("private detail")

    end = _events(rec)[-1]
    assert end["status"] == "error"
    assert end["attrs"] == {"error": "ValueError"}
    assert "private detail" not in repr(rec.snapshot(after=None, limit=10))


def test_span_context_handle_sets_status_and_notes() -> None:
    rec = Recorder()
    with rec.span("strategy", "ema-trend", symbol="BTC/USDT") as handle:
        handle.status = "no_signal"
        handle.note(count=120)

    end = _events(rec)[-1]
    assert (end["status"], end["attrs"]) == ("no_signal", {"count": 120})


class _BrokenDeque(deque[object]):
    def append(self, _item: object) -> None:
        raise RuntimeError("ring broken")


def test_recorder_failures_are_swallowed_and_logged(caplog: pytest.LogCaptureFixture) -> None:
    rec = Recorder()
    rec._events = _BrokenDeque()  # type: ignore[assignment]

    with caplog.at_level(logging.WARNING, logger="taos.activity"):
        span = rec.start("llm", "chat")
        rec.end(span, "ok")
        rec.point("data", "candles", "ok")
        with rec.span("scheduler", "job") as handle:
            handle.note(count=1)
            result = 42

    assert result == 42
    assert "activity recorder failed" in caplog.text


def test_module_level_helpers_use_the_installed_recorder() -> None:
    mine = Recorder()
    previous = activity.install(mine)
    try:
        with activity.task("autopilot"):
            assert activity.current_task() == "autopilot"
            activity.point("risk", "R18", "rejected", symbol="BTC/USDT")
        assert activity.current_task() == "agent"
    finally:
        activity.install(previous)

    assert _events(mine)[0]["kind"] == "risk"


def test_recording_is_thread_safe() -> None:
    rec = Recorder(size=10_000)

    def work() -> None:
        for _ in range(500):
            with rec.span("data", "candles"):
                pass

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(rec) == 8 * 500 * 2
    seqs = [e["seq"] for e in rec.snapshot(after=0, limit=200)["events"]]  # type: ignore[index, union-attr]
    assert seqs == list(range(1, 201))
