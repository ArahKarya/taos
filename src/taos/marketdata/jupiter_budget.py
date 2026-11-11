"""Batas laju API quote Jupiter gratis (lite-api) dan pembaginya ke dua jalur (review #132 H1).

lite-api membatasi ~5 permintaan per jendela 10 detik per IP (header `x-ratelimit-*`, diamati
2026-11-11); lebih dari itu dijawab 429. Budget dibagi tetap: jalur feed 3 / 10 s (boleh
menunggu, di luar lock), jalur order 2 / 10 s (di bawah `oms.lock`, tidak pernah menunggu).
Mekanisme jalur bersama semua DEX ada di `taos.marketdata.dex_budget`.
"""

from taos.marketdata.dex_budget import (
    FRESHNESS_MARGIN_S,
    GUARDIAN_POLL_S,
    DexBudget,
    LaneExhaustedError,
    RateLane,
)

__all__ = [
    "CALLS_PER_LEVEL",
    "FEED_LANE_CALLS",
    "FRESHNESS_MARGIN_S",
    "GUARDIAN_POLL_S",
    "JUPITER_BUDGET",
    "ORDER_LANE_CALLS",
    "RATE_WINDOW_S",
    "LaneExhaustedError",
    "RateLane",
    "feed_calls_per_window",
    "order_calls_per_trade",
]

RATE_WINDOW_S = 10.0
FEED_LANE_CALLS = 3
ORDER_LANE_CALLS = 2
CALLS_PER_LEVEL = 2  # satu level = quote beli + quote jual
JUPITER_BUDGET = DexBudget("Jupiter", RATE_WINDOW_S, FEED_LANE_CALLS, ORDER_LANE_CALLS,
                           CALLS_PER_LEVEL)  # fmt: skip


def feed_calls_per_window(quote_ttl_s: int, symbols: int) -> int:
    """Permintaan feed terburuk dalam satu jendela geser: tiap simbol diperbarui per TTL."""
    return JUPITER_BUDGET.feed_calls_per_window(quote_ttl_s, symbols)


def order_calls_per_trade(book_levels: int) -> int:
    """Satu order: level book di luar level pertama (yang dipakai feed) + satu quote fill."""
    return JUPITER_BUDGET.order_calls_per_trade(book_levels)
