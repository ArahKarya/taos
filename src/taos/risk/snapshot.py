"""Masukan Risk Engine: snapshot keadaan (dari cache OMS/market data, bukan LLM) dan batas efektif.

Semua objek frozen sehingga evaluasi deterministik: snapshot + intent yang sama selalu
menghasilkan keputusan yang sama (invarian 8.4 nomor 5).
"""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from types import MappingProxyType
from typing import Literal

from taos.config.schema import USD_BASES, Mode, RiskConfig, TaosConfig
from taos.domain.types import Balance, MarketRules, OrderBook, Position, PriceQuote, Side
from taos.venues.base import VenueCapabilities

KillMode = Literal["kill", "panic"]
VenueKind = Literal["paper", "ccxt"]
VenueMarket = Literal["spot", "perp"]


def _frozen[K, V](mapping: Mapping[K, V]) -> Mapping[K, V]:
    return MappingProxyType(dict(mapping))


@dataclass(frozen=True)
class ActiveOrder:
    """Order aktif atau in-flight (APPROVED..PARTIALLY_FILLED) untuk committed exposure (8.1)."""

    venue: str
    symbol: str
    side: Side
    remaining_qty: Decimal
    price: Decimal  # harga limit, atau harga acuan saat disetujui untuk market
    reduce_only: bool


@dataclass(frozen=True)
class KillState:
    global_mode: KillMode | None = None
    venues: Mapping[str, KillMode] = field(default_factory=dict[str, KillMode])

    def __post_init__(self) -> None:
        object.__setattr__(self, "venues", _frozen(self.venues))

    def active_for(self, venue: str) -> KillMode | None:
        return self.global_mode or self.venues.get(venue)


@dataclass(frozen=True)
class RiskSnapshot:
    now: datetime
    mode: Mode
    equity: Decimal
    day_start_equity: Decimal
    peak_equity: Decimal
    venue_kinds: Mapping[str, VenueKind]
    capabilities: Mapping[str, VenueCapabilities]
    market_rules: Mapping[str, MarketRules]
    quotes: Mapping[str, PriceQuote]
    books: Mapping[str, OrderBook]
    atr: Mapping[str, Decimal]
    balances: Mapping[str, Balance]
    positions: tuple[Position, ...] = ()
    active_orders: tuple[ActiveOrder, ...] = ()
    reconciliation_ok: Mapping[str, bool] = field(default_factory=dict[str, bool])
    # Venue tanpa entri dianggap spot (pilihan paling ketat: tidak boleh short).
    venue_markets: Mapping[str, VenueMarket] = field(default_factory=dict[str, VenueMarket])
    orders_last_minute: int = 0
    orders_today: int = 0
    llm_cost_today: Decimal = Decimal(0)
    llm_unpriced_today: bool = False
    # Ledger biaya tidak terbaca: R17 menolak order pembuka (fail-closed), exit tetap jalan.
    llm_cost_unknown: bool = False
    # Ada posisi yang tidak bisa dinilai (quote hilang/basi): ekuitas tidak bisa dipercaya untuk
    # R15/R16, jadi order pembuka ditolak tanpa memicu kill switch palsu.
    equity_complete: bool = True
    # B56: fee transaksi on-chain gagal yang belum dibukukan, per venue (diisi OMS dari journal).
    # R5 menolak order pembuka venue itu; ekuitas, R15/R16, dan exit tidak terpengaruh.
    pending_tx_fees: Mapping[str, int] = field(default_factory=dict[str, int])
    fee_rate: Decimal = Decimal("0.001")
    kill: KillState = field(default_factory=KillState)
    cooldown_until: datetime | None = None

    def __post_init__(self) -> None:
        for name in (
            "venue_kinds", "capabilities", "market_rules", "quotes", "books", "atr", "balances",
            "reconciliation_ok", "venue_markets", "pending_tx_fees",
        ):  # fmt: skip
            object.__setattr__(self, name, _frozen(getattr(self, name)))

    def position(self, venue: str, symbol: str) -> Position | None:
        for position in self.positions:
            if position.venue == venue and position.symbol == symbol and position.qty != 0:
                return position
        return None

    def with_order(self, order: ActiveOrder) -> "RiskSnapshot":
        """Snapshot setelah order disetujui (dipakai OMS dan property test)."""
        return replace(self, active_orders=(*self.active_orders, order))


# Batas yang makin ketat jika nilainya makin besar; batas lain makin ketat jika makin kecil.
_HIGHER_IS_STRICTER = frozenset({"min_stop_atr_mult", "liquidation_atr_mult"})
# Hanya batas yang berlaku untuk order PEMBUKA boleh di-override strategi. Batas yang juga
# berlaku saat keluar (R7 emergency slippage, R13 book share) bisa mengunci strategi di posisinya;
# R15/R16 memicu kill switch seluruh profil (review silang #48).
OVERRIDABLE_LIMITS = frozenset(
    {
        "max_order_pct",
        "max_asset_exposure_pct",
        "max_gross_exposure_pct",
        "max_risk_per_trade_pct",
        "max_price_deviation_pct",
        "min_stop_atr_mult",
        "max_leverage",
        "max_gross_exposure_perp_pct",
        "liquidation_atr_mult",
    }
)


@dataclass(frozen=True)
class RiskLimits:
    """Batas efektif: config profil, yang hanya boleh diperketat oleh strategi."""

    config: RiskConfig
    llm_research_budget_usd: Decimal
    llm_cost_ratio_monthly_pct: Decimal
    # Mata uang dasar berpatok USD (USDT/USDC): batas USD bisa dibandingkan langsung dengan
    # ekuitas/notional. Selain itu (IDR) tidak ada kurs, jadi batas USD tidak dipakai (B50).
    base_is_usd: bool = True
    llm_live_budget_usd: Decimal | None = None

    @classmethod
    def from_config(cls, config: TaosConfig) -> "RiskLimits":
        return cls(
            config=config.risk,
            llm_research_budget_usd=config.llm.research_budget_usd,
            llm_cost_ratio_monthly_pct=config.llm.cost_ratio_monthly,
            base_is_usd=config.base_currency in USD_BASES,
            llm_live_budget_usd=config.llm.live_budget_usd,
        )

    def tightened(self, overrides: Mapping[str, Decimal]) -> "RiskLimits":
        """Terapkan `risk_overrides` strategi; melonggarkan batas ditolak (B11/B12)."""
        updates: dict[str, Decimal] = {}
        for name, value in overrides.items():
            current = getattr(self.config, name, None)
            if isinstance(current, Decimal) and name not in OVERRIDABLE_LIMITS:
                raise ValueError(f"risk override {name!r} cannot be overridden by a strategy")
            if not isinstance(current, Decimal):
                raise ValueError(f"risk override {name!r} is not a numeric risk limit")
            looser = value < current if name in _HIGHER_IS_STRICTER else value > current
            if looser:
                raise ValueError(
                    f"risk override {name}={value} would loosen the profile limit {current}"
                )
            updates[name] = value
        return replace(self, config=self.config.model_copy(update=updates))

    def llm_budget(self, mode: Mode, equity: Decimal) -> Decimal:
        """Anggaran LLM harian (USD). Live + mata uang dasar USD: rasio ekuitas (B10). Live +
        non-USD (IDR): `llm.live_budget_usd` eksplisit — ekuitas IDR tidak bisa dikonversi tanpa
        kurs; tanpa nilai itu anggaran 0 (fail-closed; validasi config juga menolaknya)."""
        if mode != "live":
            return self.llm_research_budget_usd
        if self.base_is_usd:
            return equity * self.llm_cost_ratio_monthly_pct / 100 / 30
        return self.llm_live_budget_usd if self.llm_live_budget_usd is not None else Decimal(0)

    def micro_order_cap(self) -> Decimal | None:
        """Plafon order live_micro dalam mata uang dasar; None = tidak bisa ditentukan."""
        if self.config.max_micro_order_quote is not None:
            return self.config.max_micro_order_quote
        return self.config.max_micro_order_usd if self.base_is_usd else None
