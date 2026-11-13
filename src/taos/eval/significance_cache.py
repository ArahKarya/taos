"""Cache signifikansi live (Q1, review H1/M4): LRU terbatas, hasil tak lengkap berumur pendek.

Monte Carlo live bisa berjalan di proses daemon (checklist promosi `ui.promotion`, aksi promosi)
dan di dashboard. Hasil lengkap disimpan sampai terdesak (kunci pemanggil sudah memuat trade
tertutup terakhir, jumlah percobaan, dan hari UTC: data baru = kunci baru). Hasil tak lengkap
(harga tak terbaca) hanya disimpan `INCOMPLETE_TTL_S` detik: tidak dihitung ulang di tiap
permintaan, tetapi cepat pulih saat harga tersedia lagi.
"""

import threading
import time
from collections import OrderedDict
from collections.abc import Hashable

__all__ = ["INCOMPLETE_TTL_S", "ResultCache"]

INCOMPLETE_TTL_S = 60.0


def _monotonic() -> float:
    return time.monotonic()


class ResultCache[K: Hashable, V]:
    """Aman dipakai lintas thread; `max_items` membatasi memori."""

    def __init__(self, max_items: int, incomplete_ttl_s: float = INCOMPLETE_TTL_S) -> None:
        if max_items < 1:
            raise ValueError("max_items must be at least 1")
        self._max = max_items
        self._ttl = incomplete_ttl_s
        self._items: OrderedDict[K, tuple[V, float | None]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: K) -> V | None:
        with self._lock:
            found = self._items.get(key)
            if found is None:
                return None
            value, expires = found
            if expires is not None and _monotonic() >= expires:
                del self._items[key]
                return None
            self._items.move_to_end(key)
            return value

    def put(self, key: K, value: V, *, complete: bool) -> None:
        expires = None if complete else _monotonic() + self._ttl
        with self._lock:
            self._items[key] = (value, expires)
            self._items.move_to_end(key)
            while len(self._items) > self._max:
                self._items.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)
