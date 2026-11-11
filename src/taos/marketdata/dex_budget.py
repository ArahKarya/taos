"""Budget laju API quote DEX publik gratis, dibagi ke dua jalur (review #132 H1), per penyedia.

- **jalur feed**: quote bid/ask yang dipakai feed harga dan feed stop guardian. Boleh menunggu
  slot, tetapi menunggu di LUAR lock apa pun yang dibutuhkan pemanggil lain.
- **jalur order**: level book tambahan dan quote fill paper. Dipanggil OMS di bawah `oms.lock`,
  jadi TIDAK PERNAH menunggu: slot habis = gagal cepat (transient), tanpa retry.

Guardian tidak bisa dibuat buta oleh order (atau exit yang ditolak berulang) karena jalur feed
punya slot sendiri. Validasi config (`config/validate.py`) memastikan kebutuhan feed dan order
muat di jalurnya untuk penyedia chain venue. Satu "permintaan" = satu permintaan HTTP: quote
Jupiter = 1 GET; quote Uniswap = 1 batch JSON-RPC (semua tier + gas + chain id sekaligus).
"""

import math
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

GUARDIAN_POLL_S = 1  # feed guardian (runtime) mem-poll tiap detik
FRESHNESS_MARGIN_S = 2  # jarak aman antara umur quote terburuk dan batas basi


@dataclass(frozen=True)
class DexBudget:
    """Batas laju satu penyedia quote dan pembagiannya. `calls_per_level` = beli + jual."""

    provider: str
    window_s: float
    feed_calls: int
    order_calls: int
    calls_per_level: int = 2

    def feed_calls_per_window(self, quote_ttl_s: int, symbols: int) -> int:
        """Permintaan feed terburuk dalam satu jendela geser: tiap simbol diperbarui per TTL."""
        return symbols * self.calls_per_level * math.ceil(self.window_s / quote_ttl_s)

    def order_calls_per_trade(self, book_levels: int) -> int:
        """Satu order: level book di luar level pertama (yang dipakai feed) + satu quote fill."""
        return self.calls_per_level * (book_levels - 1) + 1

    def max_symbols(self, quote_ttl_s: int) -> int:
        """Simbol terbanyak yang feed-nya muat di jalur feed (minimal 1 untuk pesan error)."""
        return max(self.feed_calls // self.feed_calls_per_window(quote_ttl_s, 1), 1)


class LaneExhaustedError(Exception):
    """Slot jalur non-blocking habis: permintaan TIDAK dikirim."""


@dataclass
class RateLane:
    """Jendela geser `calls` permintaan per `window` detik (monotonic)."""

    calls: int
    window: float
    monotonic: Callable[[], float]
    sleep: Callable[[float], None]
    provider: str = "Jupiter"
    _sent: deque[float] = field(default_factory=deque[float])
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def acquire(self, *, blocking: bool) -> None:
        with self._lock:
            now = self.monotonic()
            while self._sent and self._sent[0] <= now - self.window:
                self._sent.popleft()
            if len(self._sent) < self.calls:
                self._sent.append(now)
                return
            wait = self._sent[0] + self.window - now
            if not blocking:
                raise LaneExhaustedError(
                    f"{self.provider} rate budget exhausted; retry in {wait:.1f}s"
                )
            # Pesan slot masa depan di bawah lock, lalu tunggu DI LUAR lock jalur.
            slot = self._sent.popleft() + self.window
            self._sent.append(slot)
        self.sleep(wait)


def lanes(
    budget: DexBudget, monotonic: Callable[[], float], sleep: Callable[[float], None]
) -> tuple[RateLane, RateLane]:
    """(jalur feed, jalur order) untuk satu sumber quote."""
    return (
        RateLane(budget.feed_calls, budget.window_s, monotonic, sleep, budget.provider),
        RateLane(budget.order_calls, budget.window_s, monotonic, sleep, budget.provider),
    )
