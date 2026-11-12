"""Satu `ProfileView` per profil. Kegagalan membaca satu profil menjadi kotak error, bukan 500."""

import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from taos.config.loader import ConfigError, load_config
from taos.config.profile import ProfileError, ProfilePaths, profile_paths
from taos.config.schema import TaosConfig
from taos.dashboard import fmt, queries, readonly
from taos.dashboard.board import read_board
from taos.dashboard.skills_ro import load_strategies
from taos.dashboard.views import ProfileView, StrategyView, VenueView
from taos.obs.logging import redact
from taos.risk.snapshot import RiskLimits
from taos.runtime import running_pid

_log = logging.getLogger("taos.dashboard")

# Kesalahan yang wajar saat DB dikunci, sedang dimigrasi, rusak, atau config tidak valid.
_EXPECTED = (sqlite3.Error, OSError, ConfigError, ProfileError, readonly.SchemaNotReadyError)


@dataclass(frozen=True)
class CollectOptions:
    timeout_s: float = readonly.DEFAULT_TIMEOUT_S
    signal_limit: int = 15
    notices_per_source: int = 5


def collect_profile(name: str, options: CollectOptions, now: datetime | None = None) -> ProfileView:
    moment = now or datetime.now(UTC)
    try:
        return _collect(profile_paths(name), options, moment)
    except _EXPECTED as exc:
        return ProfileView(name=name, error=describe_error(exc))
    except Exception:
        # Bug yang tak terduga tetap tidak boleh menjatuhkan profil lain; detail ke log saja.
        _log.exception("dashboard could not read profile %s", name)
        return ProfileView(name=name, error="unexpected error while reading this profile (see log)")


# Path absolut (mis. /var/lib/taos/profiles/x/trades.db) diringkas ke nama berkasnya (L7).
_ABSOLUTE_PATH = re.compile(r"(?:/[^/\s'\"]+)+/([^/\s'\"]+)")


def describe_error(exc: BaseException) -> str:
    message = _ABSOLUTE_PATH.sub(r"\1", str(exc))
    return redact(f"{type(exc).__name__}: {message}")


def _collect(paths: ProfilePaths, options: CollectOptions, now: datetime) -> ProfileView:
    config = load_config(paths.config)
    conn = readonly.open_readonly(paths.trades_db, timeout_s=options.timeout_s)
    try:
        readonly.require_current_schema(conn, "trades")
        return _from_journal(paths, config, conn, options, now)
    finally:
        conn.close()


def _from_journal(
    paths: ProfilePaths,
    config: TaosConfig,
    conn: sqlite3.Connection,
    options: CollectOptions,
    now: datetime,
) -> ProfileView:
    equity = queries.equity(conn, now, config.base_currency)
    spent = queries.llm_cost_today(conn, now)
    current = equity.latest if equity.latest is not None else config.equity_allocation
    budget = RiskLimits.from_config(config).llm_budget(config.mode, current)
    strategies, strategy_errors = _strategies(paths)
    return ProfileView(
        name=paths.name,
        mode=config.mode,
        base_currency=config.base_currency,
        venues=_venues(config),
        pid=running_pid(paths),
        kill=queries.kill_state(conn),
        equity=equity.equity,
        pnl_today=equity.pnl_today,
        drawdown_pct=equity.drawdown_pct,
        positions=queries.positions(conn, config.base_currency),
        orders=queries.active_orders(conn),
        signals=queries.signals(conn, options.signal_limit),
        reconciliations=queries.reconciliations(conn),
        strategies=strategies,
        strategy_errors=strategy_errors,
        llm_cost_today=fmt.usd_small(spent),
        llm_budget=fmt.usd_small(budget),
        notices=queries.notices(conn, options.notices_per_source),
        warnings=_warnings(spent, budget),
        board=read_board(paths.state_db, now, timeout_s=options.timeout_s),
    )


def _venues(config: TaosConfig) -> tuple[VenueView, ...]:
    return tuple(
        VenueView(name, v.type, v.market, v.exchange or "-", v.testnet)
        for name, v in sorted(config.venues.items())
    )


def _strategies(paths: ProfilePaths) -> tuple[tuple[StrategyView, ...], int]:
    report = load_strategies(paths.skills)
    views = tuple(
        StrategyView(
            s.spec.name, s.spec.status, s.spec.version, s.spec.timeframe, ", ".join(s.spec.symbols)
        )
        for s in report.runnable()
    )
    return views, len(report.errors)


def _warnings(spent: Decimal, budget: Decimal) -> tuple[str, ...]:
    if spent >= budget:
        return ("LLM budget for today is used up; agents are not woken",)
    return ()
