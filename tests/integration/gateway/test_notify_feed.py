"""FR-MD-03 lewat jalur notifikasi: harga basi → outbox (level errors), notify_level dihormati."""

import sqlite3
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta

import pytest

from taos.config.schema import TaosConfig
from taos.gateway import notifier as notifier_module
from taos.gateway.notifier import Notifier
from taos.gateway.outbox import Outbox, queue_and_wait
from taos.run import notifier_for
from taos.runtime import TradingRuntime, build_paper_runtime
from tests.integration.gateway.test_notify import OPERATOR, SYMBOL, Sink, _profile
from tests.integration.test_operator import FakeSource


@pytest.fixture
def runtime() -> Iterator[TradingRuntime]:
    _profile()
    rt = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    yield rt
    rt.close()


@pytest.mark.parametrize("level", ["errors", "none"])
def test_stale_price_feed_is_notified_once_and_recovery_once(
    runtime: TradingRuntime, level: str
) -> None:
    now = [datetime.now(UTC)]
    stale: list[tuple[str, ...]] = [()]
    sink = Sink()
    config = TaosConfig.model_validate(
        {
            **runtime.config.model_dump(mode="json"),
            "gateway": {"telegram": {"allowed_user_ids": [OPERATOR], "notify_level": level}},
        }
    )
    sink.bind(runtime.paths)
    notifier = Notifier(
        runtime.paths, config, venues=("paper",), interval_s=0,
        clock=lambda: now[0], feed_stale=lambda: stale[0],
    )  # fmt: skip
    notifier.tick()
    now[0] += timedelta(minutes=5)
    stale[0] = (SYMBOL,)
    notifier.tick()
    notifier.tick()
    stale[0] = ()
    notifier.tick()
    notifier.tick()
    notifier.close()

    texts = [t for t in sink.texts if "Price feed" in t]
    if level == "none":
        assert texts == []
        return
    assert len(texts) == 2, texts
    assert SYMBOL in texts[0]
    assert "stale" in texts[0]
    assert "fresh again" in texts[1]


def test_daemon_wires_the_runtime_feed_into_the_notifier(runtime: TradingRuntime) -> None:
    """Notifier yang dirakit `taos run` membaca feed runtime (bukan hanya parameter test)."""
    notifier = notifier_for(runtime.paths, runtime.config, runtime)
    try:
        assert notifier.watches_price_feed
    finally:
        notifier.close()


# --- antrian shutdown (FR-CLI-04) ----------------------------------------------------------


def test_queue_and_wait_returns_once_the_outbox_sent_it(runtime: TradingRuntime) -> None:
    sent: list[str] = []
    outbox = Outbox(runtime.paths.state_db, lambda _chat, text: sent.append(text), header="H",
                    min_interval_s=0)  # fmt: skip
    outbox.start()
    try:
        done = queue_and_wait(runtime.paths.state_db, [OPERATOR], ["bye"], timeout_s=5)
    finally:
        outbox.stop()

    assert done is True
    assert any("bye" in s for s in sent)


def test_queue_and_wait_gives_up_without_an_outbox(runtime: TradingRuntime) -> None:
    sink = Sink()
    sink.bind(runtime.paths)

    done = queue_and_wait(runtime.paths.state_db, [OPERATOR], ["bye"], timeout_s=0.2)

    assert done is False
    assert sink.texts == ["bye"]  # tetap di antrian: terkirim saat start berikutnya


def test_failed_commit_replays_the_stale_feed_notice(
    runtime: TradingRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [datetime.now(UTC)]
    sink = Sink()
    sink.bind(runtime.paths)
    config = TaosConfig.model_validate(
        {
            **runtime.config.model_dump(mode="json"),
            "gateway": {"telegram": {"allowed_user_ids": [OPERATOR], "notify_level": "errors"}},
        }
    )
    notifier = Notifier(runtime.paths, config, venues=("paper",), interval_s=0,
                        clock=lambda: now[0], feed_stale=lambda: (SYMBOL,))  # fmt: skip
    real = notifier_module.enqueue
    failed: list[bool] = []

    def flaky(conn: sqlite3.Connection, recipients: Sequence[int], texts: Sequence[str]) -> None:
        if any("Price feed" in t for t in texts) and not failed:
            failed.append(True)
            raise RuntimeError("disk full")
        real(conn, recipients, texts)

    monkeypatch.setattr(notifier_module, "enqueue", flaky)
    now[0] += timedelta(minutes=5)
    notifier.tick()  # commit gagal: episode belum dianggap terkirim
    notifier.tick()
    notifier.close()

    assert failed == [True]
    assert len([t for t in sink.texts if "Price feed" in t]) == 1
