"""Pemicu monitor deterministik (FR-SCH-03), tanpa LLM dan tanpa I/O.

Dua jenis pemicu:
- **relatif baseline** (`move_pct`, `balance_drop_pct`): dibandingkan dengan nilai saat agent
  terakhir dibangunkan; baseline maju setelah bangun.
- **level** (`funding_abs_gte`, `spread_pct_gte`, `position_pnl_pct_lte/_gte`): menyala saat
  ambang dilewati, lalu tidak menyala lagi sebelum nilainya kembali ke sisi aman (edge-trigger),
  agar kondisi yang bertahan lama tidak membangunkan agent setiap run.

Semua angka `Decimal`; teks ditulis polos (tanpa notasi ilmiah) karena masuk ke prompt.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from taos.config.automation_schema import MonitorConfig
from taos.domain.types import PriceQuote

_HUNDRED = Decimal(100)
_SPREAD_PLACES = Decimal("0.0001")


@dataclass(frozen=True)
class Reading:
    """Hasil skrip murah satu run; persen sudah dalam satuan persen (1 = 1%)."""

    prices: Mapping[str, Decimal] = field(default_factory=dict[str, Decimal])
    spreads: Mapping[str, Decimal] = field(default_factory=dict[str, Decimal])
    pnl: Mapping[str, Decimal] = field(default_factory=dict[str, Decimal])
    funding: Mapping[str, Decimal] = field(default_factory=dict[str, Decimal])
    balance: Decimal | None = None


@dataclass(frozen=True)
class Crossing:
    key: str  # identitas pemicu level untuk dedupe, mis. "funding:BTC/USDC"
    text: str


def plain(value: Decimal) -> str:
    return format(value.normalize(), "f")


def spread_pct(quote: PriceQuote) -> Decimal:
    mid = (quote.bid + quote.ask) / 2
    return (quote.ask - quote.bid) / mid * _HUNDRED


def pnl_pct(qty: Decimal, avg_entry: Decimal, mid: Decimal) -> Decimal:
    """PnL belum terealisasi relatif harga masuk; posisi short (qty < 0) untung saat harga turun."""
    change = (mid - avg_entry) / avg_entry * _HUNDRED
    return change if qty > 0 else -change


def move_crossings(
    monitor: MonitorConfig, before: Mapping[str, Decimal], prices: Mapping[str, Decimal]
) -> list[Crossing]:
    pct = monitor.move_pct
    if pct is None:
        return []
    found: list[Crossing] = []
    for symbol, now in prices.items():
        start = before.get(symbol)
        if start is None or start <= 0:  # baseline rusak dari versi lama: jangan bagi nol (M3)
            continue
        change = (now - start) / start * _HUNDRED
        if abs(change) >= pct:
            shift = f"{plain(start)} → {plain(now)} ({change:+.2f}%, threshold ±{pct}%)"
            found.append(Crossing(f"move:{symbol}", f"price {symbol} {shift}"))
    return found


def balance_crossing(
    monitor: MonitorConfig, before: Decimal | None, now: Decimal | None, currency: str
) -> list[Crossing]:
    pct = monitor.balance_drop_pct
    if pct is None or before is None or now is None or before <= 0:
        return []
    drop = (before - now) / before * _HUNDRED
    if drop < pct:
        return []
    text = (
        f"free {currency} balance {plain(before)} → {plain(now)} (-{drop:.2f}%, threshold {pct}%)"
    )
    return [Crossing("balance", text)]


def level_crossings(monitor: MonitorConfig, reading: Reading) -> list[Crossing]:
    """Kondisi level yang sedang terlewati sekarang (dedupe dilakukan pemanggil)."""
    found: list[Crossing] = []
    for symbol in monitor.symbols:
        found.extend(_symbol_levels(monitor, reading, symbol))
    return found


def _symbol_levels(monitor: MonitorConfig, reading: Reading, symbol: str) -> list[Crossing]:
    found: list[Crossing] = []
    funding, spread = reading.funding.get(symbol), reading.spreads.get(symbol)
    limit = monitor.funding_abs_gte
    if limit is not None and funding is not None and abs(funding) >= limit:
        text = f"funding {symbol} {plain(funding)}%/h (|rate| ≥ {limit}%/h)"
        found.append(Crossing(f"funding:{symbol}", text))
    widest = monitor.spread_pct_gte
    if widest is not None and spread is not None and spread >= widest:
        text = f"spread {symbol} {spread.quantize(_SPREAD_PLACES)}% ≥ {widest}%"
        found.append(Crossing(f"spread:{symbol}", text))
    found.extend(_pnl_levels(monitor, symbol, reading.pnl.get(symbol)))
    return found


def _pnl_levels(monitor: MonitorConfig, symbol: str, pnl: Decimal | None) -> list[Crossing]:
    if pnl is None:
        return []
    low, high = monitor.position_pnl_pct_lte, monitor.position_pnl_pct_gte
    if low is not None and pnl <= low:
        return [Crossing(f"pnl_lte:{symbol}", f"unrealized PnL {symbol} {pnl:+.2f}% ≤ {low}%")]
    if high is not None and pnl >= high:
        return [Crossing(f"pnl_gte:{symbol}", f"unrealized PnL {symbol} {pnl:+.2f}% ≥ {high}%")]
    return []
