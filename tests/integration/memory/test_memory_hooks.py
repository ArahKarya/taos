"""FR-MEM-02/03: hook MemoryProvider dipanggil di titik yang benar dan gagalnya terkurung;
memori trade menyertakan trade lampau dengan kondisi pasar serupa beserta hasilnya."""

import logging
import uuid
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.config.profile import ProfilePaths, init_profile
from taos.context.compress import Compressor
from taos.core.loop import Agent
from taos.core.session_store import SessionStore
from taos.domain.types import Candle
from taos.journal import db
from taos.llm.scripted import ScriptedModelClient
from taos.llm.types import Message, NormalizedResponse, PermanentLlmError, Usage
from taos.marketdata.cache import MarketCache
from taos.memory.provider import MemoryManager, MemoryProvider, TradeMemoryProvider
from taos.prompt.builder import SystemPrompt
from taos.runtime import LiveMarket
from taos.tools.dispatch import Dispatcher
from taos.tools.registry import ToolRegistry
from tests.integration.test_operator import FakeSource
from tests.unit.memory.test_similar import series

D = Decimal
NOW = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
PROMPT = SystemPrompt.of("sys")


class Spy(MemoryProvider):
    def __init__(self, *, fail: bool = False) -> None:
        self.events: list[tuple[str, ...]] = []
        self.fail = fail

    def _seen(self, *event: str) -> None:
        self.events.append(event)
        if self.fail:
            raise RuntimeError("provider down")

    def sync_turn(self, user_text: str, reply: str) -> None:
        self._seen("sync_turn", user_text, reply)

    def on_session_end(self, session_id: str) -> None:
        self._seen("on_session_end", session_id)

    def on_pre_compress(self, session_id: str) -> str | None:
        self._seen("on_pre_compress", session_id)
        return "durable: operator prefers spot only"

    def on_delegation(self, role: str, goal: str, summary: str) -> None:
        self._seen("on_delegation", role, goal, summary)


@pytest.fixture
def paths() -> ProfilePaths:
    return init_profile("demo").paths


@pytest.fixture
def store(paths: ProfilePaths) -> Iterator[SessionStore]:
    opened = SessionStore.open(paths.state_db)
    yield opened
    opened.close()


def say(text: str) -> NormalizedResponse:
    return NormalizedResponse(text, (), "stop", Usage(1, 1), "m")


def _agent(store: SessionStore, model: object, hooks: object) -> Agent:
    record = store.create_session(profile="demo", model="m", system_prompt=PROMPT.text,
                                  toolsets=())  # fmt: skip
    view = ToolRegistry().view(())
    return Agent(session=record, prompt=PROMPT, store=store, model=model,  # type: ignore[arg-type]
                 dispatcher=Dispatcher(view), tools=view.specs(),
                 hooks=hooks)  # type: ignore[arg-type]  # fmt: skip


# --- MemoryManager --------------------------------------------------------------------------


def test_manager_contains_provider_failures(caplog: pytest.LogCaptureFixture) -> None:
    broken, spy = Spy(fail=True), Spy()
    manager = MemoryManager([broken, spy])

    with caplog.at_level(logging.ERROR, logger="taos.memory"):
        manager.sync_turn("hi", "hello")
        manager.on_session_end("s1")
        kept = manager.on_pre_compress("s1")
        manager.on_delegation("sentiment", "community_sentiment", "neutral")

    assert [e[0] for e in spy.events] == [
        "sync_turn", "on_session_end", "on_pre_compress", "on_delegation"
    ]  # fmt: skip
    assert kept == "durable: operator prefers spot only"  # provider yang gagal dilewati
    assert len([r for r in caplog.records if "provider down" in (r.exc_text or "")]) == 4


# --- sync_turn / on_session_end lewat Agent -------------------------------------------------


def test_sync_turn_runs_once_per_completed_turn_with_the_raw_text(store: SessionStore) -> None:
    spy = Spy()
    manager = MemoryManager([spy])
    agent = _agent(store, ScriptedModelClient((say("one"), say("two"))), manager)

    agent.run_turn("first")
    agent.run_turn("second")

    assert spy.events == [("sync_turn", "first", "one"), ("sync_turn", "second", "two")]


def test_failed_turns_are_not_synced(store: SessionStore) -> None:
    class Down(ScriptedModelClient):
        def complete(self, **kwargs: object) -> object:  # type: ignore[override]
            raise PermanentLlmError("model down")

    spy = Spy()
    agent = _agent(store, Down(()), MemoryManager([spy]))

    assert agent.run_turn("hi").status == "error"
    assert spy.events == []


def test_hook_failures_never_break_the_turn(store: SessionStore) -> None:
    class Exploding:
        def sync_turn(self, user_text: str, reply: str) -> None:
            raise RuntimeError("boom")

        def on_session_end(self, session_id: str) -> None:
            raise RuntimeError("boom")

    agent = _agent(store, ScriptedModelClient((say("ok"),)), Exploding())

    assert agent.run_turn("hi").text == "ok"
    agent.end_session()
    assert store.get_session(agent.session_id).status == "ended"


def test_session_end_hook_runs_exactly_once(store: SessionStore) -> None:
    spy = Spy()
    agent = _agent(store, ScriptedModelClient(()), MemoryManager([spy]))

    agent.end_session()
    agent.end_session()

    assert spy.events == [("on_session_end", agent.session_id)]
    assert store.get_session(agent.session_id).status == "ended"


# --- on_pre_compress ------------------------------------------------------------------------


def _long_session(store: SessionStore) -> str:
    record = store.create_session(profile="demo", model="m", system_prompt="sys", toolsets=())
    for i in range(8):
        store.append_message(record.id, Message(role="user", content=f"q{i} " + "x" * 600))
        store.append_message(record.id, Message(role="assistant", content=f"a{i}"))
    return record.id


def test_pre_compress_runs_once_right_before_the_summary(store: SessionStore) -> None:
    order: list[str] = []
    spy = Spy()
    manager = MemoryManager([spy])

    def pre(session_id: str) -> str | None:
        order.append("pre_compress")
        return manager.on_pre_compress(session_id)

    def summarize(_transcript: str) -> str:
        order.append("summarize")
        return "we talked"

    small = store.create_session(profile="demo", model="m", system_prompt="s", toolsets=()).id
    compressor = Compressor(summarize=summarize, state_block=None, context_window=2_000,
                            pre_compress=pre)  # fmt: skip
    assert not compressor.maybe_compact(store, small)
    assert order == []

    session = _long_session(store)
    assert compressor.maybe_compact(store, session)

    assert order == ["pre_compress", "summarize"]
    assert spy.events == [("on_pre_compress", session)]
    summary = store.load_messages(session)[0].content
    assert "<memory-context>" in summary
    assert "durable: operator prefers spot only" in summary


def test_pre_compress_failure_does_not_stop_compaction(store: SessionStore) -> None:
    def pre(_session_id: str) -> str | None:
        raise RuntimeError("provider down")

    compressor = Compressor(summarize=lambda _t: "we talked", state_block=None,
                            context_window=2_000, pre_compress=pre)  # fmt: skip

    assert compressor.maybe_compact(store, _long_session(store))


# --- TradeMemoryProvider: dedupe per sesi ---------------------------------------------------


def _trade(paths: ProfilePaths, *,  # noqa: PLR0913 - helper test
           opened: datetime, closed: datetime | None, pnl: str | None,
           exit_role: str = "protective_stop", rationale: str = "breakout") -> None:  # fmt: skip
    with closing(db.open_database(paths.trades_db, "trades")) as conn:
        intent, entry = uuid.uuid4().hex, uuid.uuid4().hex
        conn.execute(
            "INSERT INTO order_intents (id, venue, symbol, side, type, qty, origin, rationale,"
            " session_id, message_id, created_at) VALUES (?, 'paper', 'BTC/USDT', 'buy',"
            " 'market', '0.1', 'agent', ?, 's', 'm', ?)",
            (intent, rationale, opened.isoformat()),
        )
        _order(conn, entry, intent, "entry", opened)
        conn.execute(
            "INSERT INTO trades (id, venue, symbol, entry_order_id, opened_at, closed_at,"
            " realized_at_open, realized_pnl) VALUES (?, 'paper', 'BTC/USDT', ?, ?, ?, '0', ?)",
            (uuid.uuid4().hex, entry, opened.isoformat(),
             closed.isoformat() if closed else None, pnl),
        )  # fmt: skip
        if closed is not None:
            exit_order = uuid.uuid4().hex
            _order(conn, exit_order, intent, exit_role, closed)
            conn.execute(
                "INSERT INTO fills (id, order_id, venue, venue_fill_id, qty, price, fee,"
                " fee_asset, at) VALUES (?, ?, 'paper', ?, '0.1', '100', '0', 'USDT', ?)",
                (uuid.uuid4().hex, exit_order, uuid.uuid4().hex, closed.isoformat()),
            )


def _order(conn: object, order: str, intent: str, role: str, at: datetime) -> None:
    conn.execute(  # type: ignore[attr-defined]
        "INSERT INTO orders (id, intent_id, role, client_order_id, status, qty, filled_qty,"
        " net_qty, created_at, updated_at) VALUES (?, ?, ?, ?, 'FILLED', '0.1', '0.1', '0.1',"
        " ?, ?)",
        (order, intent, role, f"taos-{order[:12]}", at.isoformat(), at.isoformat()),
    )


def test_trade_recall_is_not_repeated_until_compaction(paths: ProfilePaths) -> None:
    _trade(paths, opened=NOW - timedelta(days=2), closed=NOW - timedelta(days=1), pnl="4")
    provider = TradeMemoryProvider(paths.trades_db, symbols=("BTC/USDT",))
    manager = MemoryManager([provider])

    assert provider.prefetch("BTC?") is not None
    assert provider.prefetch("BTC?") is not None  # giliran belum selesai: kirim ulang
    manager.sync_turn("BTC?", "ok")
    assert provider.prefetch("BTC again?") is None  # sudah ada di riwayat sesi ini
    manager.on_pre_compress("s1")
    assert provider.prefetch("BTC after compaction?") is not None
    manager.sync_turn("x", "y")
    manager.on_session_end("s1")
    assert provider.prefetch("BTC in a new session?") is not None


# --- FR-MEM-03: kondisi pasar serupa --------------------------------------------------------

SPLIT = NOW - timedelta(days=5)


class History:
    """Candle tertutup sampai `end`: naik sebelum SPLIT dan sekarang, turun di antaranya."""

    def __init__(self) -> None:
        self.ends: list[datetime] = []

    def closed_candles(self, symbol: str, timeframe: str, end: datetime, count: int
                       ) -> list[Candle]:  # fmt: skip
        self.ends.append(end)
        rising = end < SPLIT or end >= NOW
        closes = [D(100 + i) if rising else D(300 - i) for i in range(count)]
        return series(closes)


def test_prefetch_adds_past_trades_in_similar_conditions(paths: ProfilePaths) -> None:
    up_entry, down_entry = NOW - timedelta(days=9), NOW - timedelta(days=3)
    _trade(paths, opened=up_entry, closed=up_entry + timedelta(hours=6), pnl="12.5")
    _trade(paths, opened=down_entry, closed=down_entry + timedelta(hours=2), pnl="-3",
           exit_role="close")  # fmt: skip
    history = History()
    provider = TradeMemoryProvider(paths.trades_db, symbols=("BTC/USDT",), history=history,
                                   clock=lambda: NOW)  # fmt: skip

    block = provider.prefetch("should we buy BTC now?")

    assert block is not None
    similar = block.split("similar market conditions", 1)[1]
    assert "Historical context, not a signal" in similar
    assert "trend up" in similar
    assert "PnL 12.5" in similar
    assert "exit stop-loss" in similar
    assert "PnL -3" not in similar  # kondisi berlawanan tidak dianggap serupa
    # Tanpa lookahead: fitur trade dihitung dari candle yang tutup sebelum entry-nya.
    assert set(history.ends) == {NOW, up_entry, down_entry}


def test_similarity_is_skipped_without_candle_history(paths: ProfilePaths) -> None:
    _trade(paths, opened=NOW - timedelta(days=2), closed=NOW - timedelta(days=1), pnl="4")

    class Empty:
        def closed_candles(self, symbol: str, timeframe: str, end: datetime, count: int
                           ) -> list[Candle]:  # fmt: skip
            return []

    provider = TradeMemoryProvider(paths.trades_db, symbols=("BTC/USDT",), history=Empty(),
                                   clock=lambda: NOW)  # fmt: skip

    block = provider.prefetch("BTC?")

    assert block is not None
    assert "Recent BTC/USDT trades" in block
    assert "similar market conditions" not in block


def test_live_market_history_has_no_lookahead() -> None:
    source = FakeSource()
    cache = MarketCache.in_memory()
    candles = series([D(100 + i) for i in range(10)])
    cache.upsert(candles)
    market = LiveMarket(source, feed=None, cache=cache, clock=lambda: NOW)  # type: ignore[arg-type]
    entry = candles[6].open_time + timedelta(minutes=30)  # candle ke-6 masih berjalan

    got = market.closed_candles("BTC/USDT", "1h", entry, 50)

    assert [c.open_time for c in got] == [c.open_time for c in candles[:6]]
    cache.close()
