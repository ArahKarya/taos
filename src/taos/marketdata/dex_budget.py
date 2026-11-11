"""Budget laju API quote DEX publik gratis, dibagi ke dua jalur (review #132 H1), per penyedia.

- **jalur feed**: quote bid/ask yang dipakai feed harga dan feed stop guardian. Boleh menunggu
  slot, tetapi menunggu di LUAR lock apa pun yang dibutuhkan pemanggil lain.
- **jalur order**: level book tambahan dan quote fill paper. Dipanggil OMS di bawah `oms.lock`,
  jadi TIDAK PERNAH menunggu: slot habis = gagal cepat (transient), tanpa retry.

Guardian tidak bisa dibuat buta oleh order (atau exit yang ditolak berulang) karena jalur feed
punya slot sendiri. Validasi config (`config/validate_dex.py`) memastikan kebutuhan feed dan
order muat di jalurnya untuk penyedia chain venue.

Satuan budget = satuan yang dihitung penyedia. Jupiter menghitung permintaan HTTP (1 quote =
1 unit). RPC publik Base menghitung ITEM JSON-RPC, termasuk tiap item di dalam batch (diukur
review #136), jadi satu quote Uniswap berbobot jumlah item batch-nya (`weight`).
"""

import bisect
import math
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

GUARDIAN_POLL_S = 1  # feed guardian (runtime) mem-poll tiap detik
FRESHNESS_MARGIN_S = 2  # jarak aman antara umur quote terburuk dan batas basi


@dataclass(frozen=True)
class DexBudget:
    """Batas laju satu penyedia quote dan pembagiannya. `calls_per_level` = beli + jual.

    `feed_calls`/`order_calls` dalam unit penyedia per `window_s`; `weight` = unit per quote.
    """

    provider: str
    window_s: float
    feed_calls: int
    order_calls: int
    calls_per_level: int = 2
    unit: str = "requests"

    def feed_calls_per_window(self, quote_ttl_s: int, symbols: int, weight: int = 1) -> int:
        """Unit feed terburuk dalam satu jendela geser: tiap simbol diperbarui per TTL."""
        return symbols * self.calls_per_level * weight * math.ceil(self.window_s / quote_ttl_s)

    def feed_capacity(self, quote_ttl_s: int) -> int:
        """Unit jalur feed yang tersedia selama satu TTL (minimal satu jendela)."""
        return self.feed_calls * max(1, int(quote_ttl_s // self.window_s))

    def order_calls_per_trade(self, book_levels: int, weight: int = 1) -> int:
        """Satu order: level book di luar level pertama (yang dipakai feed) + satu quote fill."""
        return (self.calls_per_level * (book_levels - 1) + 1) * weight

    def max_symbols(self, quote_ttl_s: int, weight: int = 1) -> int:
        """Simbol terbanyak yang feed-nya muat di jalur feed (minimal 1 untuk pesan error)."""
        need = self.feed_calls_per_window(quote_ttl_s, 1, weight)
        return max(self.feed_capacity(quote_ttl_s) // need, 1)

    def leg_wait_s(self, weight: int = 1) -> float:
        """Tunggu terburuk di tengah satu pembaruan quote bila beli + jual tak muat sekaligus."""
        return self.window_s if self.calls_per_level * weight > self.feed_calls else 0.0


class LaneExhaustedError(Exception):
    """Slot jalur non-blocking habis: permintaan TIDAK dikirim."""


@dataclass
class RateLane:
    """Jendela geser `calls` unit per `window` detik (monotonic); permintaan = `weight` unit."""

    calls: int
    window: float
    monotonic: Callable[[], float]
    sleep: Callable[[float], None]
    provider: str = "Jupiter"
    _sent: list[float] = field(default_factory=list[float])  # terurut naik
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def acquire(self, *, blocking: bool, weight: int = 1) -> None:
        if not 1 <= weight <= self.calls:
            raise LaneExhaustedError(f"{self.provider} request of {weight} units can never fit"
                                     f" a lane of {self.calls}")  # fmt: skip
        with self._lock:
            now = self.monotonic()
            cutoff = bisect.bisect_right(self._sent, now - self.window)
            del self._sent[:cutoff]
            over = len(self._sent) + weight - self.calls
            if over <= 0:
                self._sent.extend([now] * weight)
                return
            # Unit ke-`over` tertua harus keluar jendela dulu.
            at = max(self._sent[over - 1] + self.window, now)
            wait = at - now
            if not blocking:
                raise LaneExhaustedError(
                    f"{self.provider} rate budget exhausted; retry in {wait:.1f}s"
                )
            # Pesan slot masa depan di bawah lock, lalu tunggu DI LUAR lock jalur.
            del self._sent[:over]
            for _ in range(weight):
                bisect.insort(self._sent, at)
        self.sleep(wait)


def lanes(
    budget: DexBudget, monotonic: Callable[[], float], sleep: Callable[[float], None]
) -> tuple[RateLane, RateLane]:
    """(jalur feed, jalur order) untuk satu sumber quote."""
    return (
        RateLane(budget.feed_calls, budget.window_s, monotonic, sleep, budget.provider),
        RateLane(budget.order_calls, budget.window_s, monotonic, sleep, budget.provider),
    )
