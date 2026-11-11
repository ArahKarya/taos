"""Batas laju API quote Jupiter gratis (lite-api) dan pembaginya ke dua jalur (review #132 H1).

lite-api membatasi ~5 permintaan per jendela 10 detik per IP (header `x-ratelimit-*`, diamati
2026-11-11); lebih dari itu dijawab 429. Budget dibagi tetap:

- **jalur feed** (3 / 10 s): quote bid/ask yang dipakai feed harga dan feed stop guardian. Boleh
  menunggu slot, tetapi menunggu di LUAR lock apa pun yang dibutuhkan pemanggil lain.
- **jalur order** (2 / 10 s): level book tambahan dan quote fill paper. Dipanggil OMS di bawah
  `oms.lock`, jadi TIDAK PERNAH menunggu: slot habis = gagal cepat (transient), tanpa retry.

Guardian tidak bisa dibuat buta oleh order (atau exit yang ditolak berulang) karena jalur feed
punya slot sendiri. Validasi config memastikan kebutuhan feed muat di jalurnya.
"""

import math
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

RATE_WINDOW_S = 10.0
FEED_LANE_CALLS = 3
ORDER_LANE_CALLS = 2
CALLS_PER_LEVEL = 2  # satu level = quote beli + quote jual
GUARDIAN_POLL_S = 1  # feed guardian (runtime) mem-poll tiap detik
FRESHNESS_MARGIN_S = 2  # jarak aman antara umur quote terburuk dan batas basi


def feed_calls_per_window(quote_ttl_s: int, symbols: int) -> int:
    """Permintaan feed terburuk dalam satu jendela geser: tiap simbol diperbarui per TTL."""
    return symbols * CALLS_PER_LEVEL * math.ceil(RATE_WINDOW_S / quote_ttl_s)


def order_calls_per_trade(book_levels: int) -> int:
    """Satu order: level book di luar level pertama (yang dipakai feed) + satu quote fill."""
    return CALLS_PER_LEVEL * (book_levels - 1) + 1


class LaneExhaustedError(Exception):
    """Slot jalur non-blocking habis: permintaan TIDAK dikirim."""


@dataclass
class RateLane:
    """Jendela geser `calls` permintaan per `window` detik (monotonic)."""

    calls: int
    window: float
    monotonic: Callable[[], float]
    sleep: Callable[[float], None]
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
                raise LaneExhaustedError(f"Jupiter rate budget exhausted; retry in {wait:.1f}s")
            # Pesan slot masa depan di bawah lock, lalu tunggu DI LUAR lock jalur.
            slot = self._sent.popleft() + self.window
            self._sent.append(slot)
        self.sleep(wait)
