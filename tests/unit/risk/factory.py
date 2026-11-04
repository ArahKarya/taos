"""Snapshot dan intent dasar yang lulus semua pemeriksaan; test mengubah satu hal saja."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from taos.config.schema import TaosConfig
from taos.domain.types import Balance, MarketRules, OrderBook, OrderIntent, Position, PriceQuote
from taos.risk.engine import RiskEngine
from taos.risk.snapshot import RiskLimits, RiskSnapshot
from taos.venues.base import VenueCapabilities

D = Decimal
NOW = datetime(2026, 11, 4, 5, 0, tzinfo=UTC)
SYMBOLS = ("BTC/USDT", "ETH/USDT")


def config(**risk: Any) -> TaosConfig:
    return TaosConfig.model_validate(
        {"risk": {"allowlist": {"paper": list(SYMBOLS)}, **risk}, "equity_allocation": "1000"}
    )


def engine(**risk: Any) -> RiskEngine:
    return RiskEngine(RiskLimits.from_config(config(**risk)), config_hash="h" * 64)


def quote(
    symbol: str = "BTC/USDT", *, bid: str = "99.99", ask: str = "100.01", age_s: float = 1
) -> PriceQuote:
    ts = NOW - timedelta(seconds=age_s)
    return PriceQuote("paper", symbol, D(bid), D(ask), (D(bid) + D(ask)) / 2, ts, ts)


def book(symbol: str = "BTC/USDT", *, depth: str = "100") -> OrderBook:
    return OrderBook(
        "paper", symbol, ((D("99.99"), D(depth)),), ((D("100.01"), D(depth)),), NOW, NOW
    )


def rules(symbol: str = "BTC/USDT") -> MarketRules:
    base = symbol.split("/", maxsplit=1)[0]
    return MarketRules(symbol, base, "USDT", D("0.01"), D("0.00001"), D("0.00001"), D(5))


def snapshot(**overrides: Any) -> RiskSnapshot:
    values: dict[str, Any] = {
        "now": NOW,
        "mode": "paper",
        "equity": D(1000),
        "day_start_equity": D(1000),
        "peak_equity": D(1000),
        "venue_kinds": {"paper": "paper"},
        "capabilities": {"paper": VenueCapabilities(native_stop=True)},
        "market_rules": {s: rules(s) for s in SYMBOLS},
        "quotes": {s: quote(s) for s in SYMBOLS},
        "books": {s: book(s) for s in SYMBOLS},
        "atr": {s: D(2) for s in SYMBOLS},
        "balances": {"USDT": Balance("USDT", D(1000))},
        "reconciliation_ok": {"paper": True},
    }
    values.update(overrides)
    return RiskSnapshot(**values)


def intent(**overrides: Any) -> OrderIntent:
    values: dict[str, Any] = {
        "venue": "paper",
        "symbol": "BTC/USDT",
        "side": "buy",
        "type": "market",
        "qty": D("0.1"),
        "attached_stop_loss": D("97.00"),
        "intent_id": "i" * 32,
        "created_at": NOW,
    }
    values.update(overrides)
    return OrderIntent(**values)


def long_position(qty: str = "0.5", symbol: str = "BTC/USDT") -> Position:
    return Position("paper", symbol, D(qty), D(100), stop_price=D(97))


def reduce(origin: str = "agent", qty: str = "0.5", **overrides: Any) -> OrderIntent:
    return intent(
        side="sell",
        qty=D(qty),
        reduce_only=True,
        origin=origin,
        attached_stop_loss=None,
        **overrides,
    )


__all__ = ["NOW", "D", "replace"]
