"""Papan pipeline di shadow/live (F8, B49 → B57): pekerja yang terbukti tidak bisa men-trade.

Paper merakit pekerja papan dari runtime paper (`pipeline.wiring.board_handlers`). Di shadow dan
live_micro pekerja dirakit dari `BoardScope` saja:

- pembaca pasar baca-saja (`runtime.market` di daemon, sumber publik tanpa kunci untuk `--inline`);
- koneksi trades.db SENDIRI untuk ledger biaya LLM, budget harian, status kill switch, dan qty yang
  disaring dari kueri riset — tidak ada referensi ke OMS, Risk Engine, venue, signer, atau klien
  bursa; rahasia disaring ke kunci LLM/riset (`board_secrets`).

Gerbang tambahan di shadow/live:

- Budget: papan berhenti mengklaim tugas LLM saat biaya LLM hari ini (agent + papan, satu ledger)
  mencapai `pipeline.live_budget_share` x budget harian profil (R17, `llm.live_budget_usd` /
  rasio ekuitas di live). Sisa budget selalu milik agent trading.
- Kill switch aktif (global atau venue profil): papan tidak mengklaim tugas apa pun.
"""

import logging
import sqlite3
import threading
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import cast

from taos.agents.delegate import DelegationLimits
from taos.agents.wiring import DelegatorParts, assemble_delegator, journal_sensitive
from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.cost_tracking import CostRecordingModel
from taos.domain.types import Candle, OrderBook, PriceQuote
from taos.journal import db
from taos.llm.types import ModelClient
from taos.llm_budget import llm_spend
from taos.marketdata.source import MarketDataError, MarketDataSource
from taos.oms.costs import LlmCostLedger
from taos.oms.journal import OmsJournal
from taos.oms.periodic import utcnow
from taos.pipeline.analyst import AnalystBriefHandler
from taos.pipeline.board import CompleteHook
from taos.pipeline.handlers import Handler, Handlers
from taos.pipeline.runner import BoardRunner, Budget
from taos.pipeline.scan import MarketScan
from taos.pipeline.synthesis import SynthesisHandler
from taos.pipeline.wiring import (
    COST_SESSION,
    board_model,
    board_secrets,
    breaker_policy,
    proposal_notifier,
)
from taos.risk.killswitch import KillSwitchStore
from taos.runtime import TradingRuntime
from taos.tools.builtin.market_context import MarketContext, MarketReader

_log = logging.getLogger("taos.pipeline")
LIVE_BOARD_MODES = frozenset({"shadow", "live_micro"})


class BoardMarket:
    """Pembaca pasar papan di atas sumber publik (tanpa feed, cache, atau venue)."""

    def __init__(self, source: MarketDataSource) -> None:
        self._source = source

    def quote(self, symbol: str) -> PriceQuote | None:
        try:
            return self._source.quote(symbol)
        except MarketDataError as exc:
            _log.warning("board quote for %s unavailable: %s", symbol, exc)
            return None

    def book(self, symbol: str) -> OrderBook | None:
        try:
            return self._source.order_book(symbol)
        except MarketDataError as exc:
            _log.warning("board order book for %s unavailable: %s", symbol, exc)
            return None

    def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]:
        try:
            return self._source.candles(symbol, timeframe, limit=limit)
        except MarketDataError as exc:
            raise ValueError(f"candles for {symbol} unavailable: {exc}") from None

    def funding_rate(self, symbol: str) -> Decimal:
        source = getattr(self._source, "funding_rate", None)
        if not callable(source):
            raise ValueError("funding rates exist only on perpetual-futures venues")
        return cast("Decimal", source(symbol))


@dataclass(frozen=True)
class BoardScope:
    """Semua yang dipegang pekerja papan di shadow/live; tidak ada yang bisa mengirim order."""

    market: MarketReader
    venue: str
    symbols: tuple[str, ...]
    connection: sqlite3.Connection
    lock: threading.RLock = field(default_factory=threading.RLock)
    clock: Callable[[], datetime] = utcnow

    @classmethod
    def open(
        cls,
        paths: ProfilePaths,
        *,
        venue: str,
        symbols: tuple[str, ...],
        market: MarketReader,
        clock: Callable[[], datetime] = utcnow,
    ) -> "BoardScope":
        connection = db.open_database(paths.trades_db, "trades", check_same_thread=False)
        return cls(market, venue, symbols, connection, clock=clock)

    def close(self) -> None:
        with self.lock:
            self.connection.close()


def share_budget(scope: BoardScope, config: TaosConfig) -> Budget:
    """Alasan papan menunggu: bagiannya dari budget LLM harian profil sudah terpakai."""
    share = config.pipeline.live_budget_share

    def reason() -> str | None:
        spent, budget = llm_spend(scope.connection, scope.lock, config, scope.clock)
        allowed = budget * share
        if spent < allowed:
            return None
        return (f"the board's share of today's LLM budget is used up ({spent} of {allowed} USD,"
                f" {share} x {budget}); the rest stays with the trading agent")  # fmt: skip

    return reason


def kill_pause(scope: BoardScope) -> Budget:
    """Kill switch global atau venue profil aktif → papan berhenti mengklaim (fail-closed)."""

    def reason() -> str | None:
        with scope.lock:
            state = KillSwitchStore(scope.connection).state()
        mode = state.global_mode or state.venues.get(scope.venue)
        return f"kill switch is on ({mode}); board work is paused" if mode else None

    return reason


def scope_handlers(
    paths: ProfilePaths, config: TaosConfig, scope: BoardScope, model: ModelClient | None
) -> list[Handler]:
    handlers: list[Handler] = [MarketScan(scope.market, scope.symbols)]
    secrets = board_secrets(paths)
    model = board_model(config, secrets, model)
    if model is None:
        return handlers
    ledger = LlmCostLedger(scope.connection, lock=scope.lock, clock=scope.clock)
    budget = share_budget(scope, config)
    parts = DelegatorParts(
        market=MarketContext(scope.market, scope.venue, scope.symbols, clock=scope.clock),
        symbols=scope.symbols, ledger=ledger, budget=budget,
        sensitive=journal_sensitive(OmsJournal(scope.connection), scope.lock),
    )  # fmt: skip
    delegator = assemble_delegator(
        paths=paths, config=config, secrets=secrets, parts=parts, model=model,
        parent_session_id=COST_SESSION,
        limits=DelegationLimits(iteration_pool=config.pipeline.delegate_iteration_pool),
    )  # fmt: skip
    costed = CostRecordingModel(model, ledger, COST_SESSION, task="pipeline")
    handlers.append(AnalystBriefHandler(delegator))
    handlers.append(SynthesisHandler(costed, budget=budget))
    return handlers


def scope_runner(  # noqa: PLR0913 - perakitan, keyword-only selain identitas
    paths: ProfilePaths,
    config: TaosConfig,
    scope: BoardScope,
    model: ModelClient | None,
    *,
    hook: CompleteHook | None = None,
    only_run: str | None = None,
) -> BoardRunner:
    settings = config.pipeline
    return BoardRunner(
        paths.state_db,
        Handlers.of(*scope_handlers(paths, config, scope, model)),
        lease=timedelta(seconds=settings.lease_s),
        workers=settings.workers,
        budget=share_budget(scope, config),
        pause=kill_pause(scope),
        hook=hook,
        max_run_age=timedelta(hours=settings.max_run_age_h),
        policy=breaker_policy(config),
        only_run=only_run,
    )


def live_board_build(
    paths: ProfilePaths,
    config: TaosConfig,
    runtime: TradingRuntime,
    stack: ExitStack,
    *,
    model: ModelClient | None,
) -> Callable[[], BoardRunner]:
    """Perakit papan `taos run` di shadow/live: hanya `runtime.market` yang dipinjam dari runtime.

    Koneksi scope ditutup lewat `stack` SETELAH runner (didaftarkan lebih dulu, LIFO)."""

    def build() -> BoardRunner:
        venue = runtime.venue.name
        scope = BoardScope.open(paths, venue=venue, market=runtime.market,
                                symbols=tuple(config.risk.allowlist.get(venue, ())))  # fmt: skip
        stack.callback(scope.close)
        return scope_runner(paths, config, scope, model, hook=proposal_notifier(config))

    return build
