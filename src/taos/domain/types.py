"""Objek domain trading: immutable, semua angka finansial `Decimal` (CLAUDE.md aturan 3 dan 6)."""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal, get_args

Side = Literal["buy", "sell"]
OrderType = Literal["market", "limit", "stop_market", "stop_limit", "take_profit_market"]
Origin = Literal["agent", "operator", "guardian"]
OrderStatus = Literal[
    "PROPOSED",
    "APPROVED",
    "REJECTED",
    "SUBMITTING",
    "SUBMITTED",
    "PARTIALLY_FILLED",
    "FILLED",
    "CANCELLED",
    "EXPIRED",
    "VENUE_REJECTED",
]
OrderRole = Literal["entry", "protective_stop", "take_profit", "close"]
StopMode = Literal["native", "guardian"]

_NEEDS_LIMIT: frozenset[str] = frozenset({"limit", "stop_limit"})
_NEEDS_TRIGGER: frozenset[str] = frozenset({"stop_market", "stop_limit", "take_profit_market"})


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _is_decimal(value: object) -> bool:
    return isinstance(value, Decimal)


def _require_decimals(obj: object, *names: str) -> None:
    """Field finansial wajib `Decimal` berhingga (float ditolak); None hanya untuk opsional."""
    for name in names:
        value: object = getattr(obj, name)
        if value is None:
            continue
        if not isinstance(value, Decimal):
            raise TypeError(f"{name} must be Decimal, got {type(value).__name__}")
        if not value.is_finite():
            raise ValueError(f"{name} must be finite")


def _require_choice(name: str, value: str, allowed: tuple[str, ...]) -> None:
    if value not in allowed:
        raise ValueError(f"{name} must be one of {allowed}, got {value!r}")


@dataclass(frozen=True)
class OrderIntent:
    """Niat order. `origin` hanya diisi oleh kode (tool agent selalu `agent`, FR-SEC-07)."""

    venue: str
    symbol: str
    side: Side
    type: OrderType
    qty: Decimal
    limit_price: Decimal | None = None
    trigger_price: Decimal | None = None
    attached_stop_loss: Decimal | None = None
    reduce_only: bool = False
    leverage: Decimal | None = None
    origin: Origin = "agent"
    strategy_id: str = ""
    signal_id: str | None = None
    rationale: str = ""
    session_id: str = ""
    message_id: str = ""
    intent_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    created_at: datetime = field(default_factory=_utcnow)

    def __post_init__(self) -> None:
        _require_choice("side", self.side, get_args(Side))
        _require_choice("type", self.type, get_args(OrderType))
        _require_choice("origin", self.origin, get_args(Origin))
        try:
            _require_decimals(
                self, "qty", "limit_price", "trigger_price", "attached_stop_loss", "leverage"
            )
        except ValueError:
            raise ValueError("qty and prices must be finite Decimals") from None
        if self.qty <= 0:
            raise ValueError("qty must be > 0")
        for name in ("limit_price", "trigger_price", "attached_stop_loss", "leverage"):
            value: Decimal | None = getattr(self, name)
            if value is not None and value <= 0:
                raise ValueError(f"{name} must be > 0")
        if self.type in _NEEDS_LIMIT and self.limit_price is None:
            raise ValueError(f"limit_price is required for {self.type} orders")
        if self.type in _NEEDS_TRIGGER and self.trigger_price is None:
            raise ValueError(f"trigger_price is required for {self.type} orders")

    @property
    def opens_position(self) -> bool:
        return not self.reduce_only


@dataclass(frozen=True)
class MarketRules:
    symbol: str
    base: str
    quote: str
    tick_size: Decimal
    lot_size: Decimal
    min_qty: Decimal
    min_notional: Decimal
    # Perps (F6): maintenance margin rate dan leverage maks dari venue; spot tidak memakainya.
    maintenance_margin: Decimal = Decimal("0.005")
    max_leverage: Decimal | None = None

    def __post_init__(self) -> None:
        _require_decimals(
            self, "tick_size", "lot_size", "min_qty", "min_notional", "maintenance_margin",
            "max_leverage",
        )  # fmt: skip
        for name in ("tick_size", "lot_size"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be > 0")
        if self.min_qty < 0 or self.min_notional < 0:
            raise ValueError("min_qty and min_notional cannot be negative")


@dataclass(frozen=True)
class Balance:
    asset: str
    free: Decimal
    locked: Decimal = Decimal(0)

    def __post_init__(self) -> None:
        _require_decimals(self, "free", "locked")
        if self.free < 0 or self.locked < 0:
            raise ValueError("balance cannot be negative")

    @property
    def total(self) -> Decimal:
        return self.free + self.locked


@dataclass(frozen=True)
class Position:
    """Posisi per venue+simbol. `qty` bertanda: positif long, negatif short."""

    venue: str
    symbol: str
    qty: Decimal
    avg_entry: Decimal
    stop_price: Decimal | None = None
    stop_mode: StopMode | None = None
    realized_pnl: Decimal = Decimal(0)
    strategy_id: str | None = None
    # Perps (F6): leverage pembuka dan harga likuidasi isolated; None untuk spot.
    leverage: Decimal | None = None
    liquidation_price: Decimal | None = None

    def __post_init__(self) -> None:
        _require_decimals(
            self, "qty", "avg_entry", "stop_price", "realized_pnl", "leverage", "liquidation_price"
        )

    @property
    def side(self) -> Literal["long", "short", "flat"]:
        if self.qty > 0:
            return "long"
        return "short" if self.qty < 0 else "flat"

    def notional(self, price: Decimal) -> Decimal:
        return abs(self.qty) * price

    @property
    def closing_side(self) -> Literal["buy", "sell"]:
        """Sisi order yang mengurangi posisi: jual untuk long, beli untuk short (B36)."""
        return "buy" if self.qty < 0 else "sell"

    def unrealized_pnl(self, price: Decimal) -> Decimal:
        return (price - self.avg_entry) * self.qty


@dataclass(frozen=True)
class Fill:
    venue: str
    venue_fill_id: str
    client_order_id: str
    symbol: str
    side: Side
    qty: Decimal
    price: Decimal
    fee: Decimal
    fee_asset: str
    at: datetime

    def __post_init__(self) -> None:
        _require_decimals(self, "qty", "price", "fee")
        if self.qty <= 0 or self.price <= 0 or self.fee < 0:
            raise ValueError("fill qty and price must be > 0 and fee >= 0")


@dataclass(frozen=True)
class VenueOrder:
    client_order_id: str
    venue_order_id: str
    symbol: str
    side: Side
    type: OrderType
    qty: Decimal
    filled_qty: Decimal
    status: OrderStatus
    limit_price: Decimal | None = None
    trigger_price: Decimal | None = None
    reduce_only: bool = False

    def __post_init__(self) -> None:
        _require_decimals(self, "qty", "filled_qty", "limit_price", "trigger_price")


@dataclass(frozen=True)
class VenueAck:
    client_order_id: str
    accepted: bool
    status: OrderStatus
    venue_order_id: str | None = None
    reason: str = ""


@dataclass(frozen=True)
class PriceQuote:
    venue: str
    symbol: str
    bid: Decimal
    ask: Decimal
    last: Decimal
    source_ts: datetime
    received_ts: datetime

    def __post_init__(self) -> None:
        _require_decimals(self, "bid", "ask", "last")
        if self.bid <= 0 or self.ask <= 0 or self.bid > self.ask:
            raise ValueError("bid and ask must be > 0 and bid <= ask")

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / 2

    @property
    def spread(self) -> Decimal:
        return self.ask - self.bid

    def age(self, now: datetime) -> timedelta:
        # Umur dihitung dari timestamp sumber, bukan saat diterima (FR-MD-03).
        return now - self.source_ts


Level = tuple[Decimal, Decimal]


@dataclass(frozen=True)
class OrderBook:
    venue: str
    symbol: str
    bids: tuple[Level, ...]  # harga turun
    asks: tuple[Level, ...]  # harga naik
    source_ts: datetime
    received_ts: datetime

    def __post_init__(self) -> None:
        for price, qty in (*self.bids, *self.asks):
            if not _is_decimal(price) or not _is_decimal(qty):
                raise TypeError("order book levels must be Decimal")
        bid_prices = [p for p, _ in self.bids]
        ask_prices = [p for p, _ in self.asks]
        if bid_prices != sorted(bid_prices, reverse=True) or ask_prices != sorted(ask_prices):
            raise ValueError("order book levels must be sorted (bids desc, asks asc)")

    @property
    def best_bid(self) -> Decimal | None:
        return self.bids[0][0] if self.bids else None

    @property
    def best_ask(self) -> Decimal | None:
        return self.asks[0][0] if self.asks else None

    def depth_within(self, pct: Decimal, side: Side) -> Decimal:
        """Qty yang tersedia dalam ±pct% dari mid di sisi yang akan diambil order `side`."""
        if self.best_bid is None or self.best_ask is None:
            return Decimal(0)
        mid = (self.best_bid + self.best_ask) / 2
        band = mid * pct / 100
        if side == "buy":
            return sum((q for p, q in self.asks if p <= mid + band), Decimal(0))
        return sum((q for p, q in self.bids if p >= mid - band), Decimal(0))


@dataclass(frozen=True)
class Candle:
    venue: str
    symbol: str
    timeframe: str
    open_time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    closed: bool = True

    def __post_init__(self) -> None:
        _require_decimals(self, "open", "high", "low", "close", "volume")
        if self.high < max(self.open, self.close, self.low) or self.low > min(
            self.open, self.close
        ):
            raise ValueError("candle high/low inconsistent with open/close")
