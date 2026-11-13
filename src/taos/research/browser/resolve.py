"""Resolusi DNS bertenggat dan berbatas untuk `AddressGuard` (review R2 M1, L7).

`getaddrinfo` memblokir tanpa batas waktu yang bisa diatur. Karena itu ia dijalankan di thread
pekerja, dan pemanggil hanya menunggu sampai tenggat: lewat tenggat = alamat diblokir (gagal
tertutup), hasil itu di-cache negatif sehingga nama yang sama tidak menunggu lagi.

- Tidak ada kunci yang dipegang selama resolusi: kunci hanya melindungi kamus. Nama yang sama
  yang ditanyakan bersamaan menunggu SATU resolusi (dedupe per host).
- Nama unik per sesi dibatasi (`max_hosts`); cache (positif + negatif) tidak pernah lebih besar.
- Thread pekerja yang tertahan dibatasi (`max_inflight`) agar resolver macet tidak membuat
  thread tanpa batas; thread itu daemon dan berakhir saat getaddrinfo menyerah sendiri.
"""

import ipaddress
import threading
import time
from collections.abc import Callable

from taos.research.errors import ResearchError
from taos.research.urls import Resolver

Outcome = ResearchError | tuple[str, ...]
MAX_HOSTS = 200
MAX_INFLIGHT = 8
RESOLVE_TIMEOUT_S = 3.0


def blocked(host: str, why: str) -> ResearchError:
    return ResearchError("invalid_input", f"blocked address: {host} {why}")


class _Pending:
    def __init__(self, started: float) -> None:
        self.started = started
        self.done = threading.Event()


class BoundedResolver:
    def __init__(
        self,
        resolver: Resolver,
        *,
        timeout_s: float = RESOLVE_TIMEOUT_S,
        max_hosts: int = MAX_HOSTS,
        max_inflight: int = MAX_INFLIGHT,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._resolver = resolver
        self._timeout_s = timeout_s
        self._max_hosts = max_hosts
        self._max_inflight = max_inflight
        self._clock = clock
        self._cache: dict[str, Outcome] = {}
        self._pending: dict[str, _Pending] = {}
        self._running = 0
        self._lock = threading.Lock()

    @property
    def size(self) -> int:
        with self._lock:
            return len(self._cache) + len(self._pending)

    def lookup(self, name: str) -> Outcome:
        with self._lock:
            cached = self._cache.get(name)
            if cached is not None:
                return cached
            pending = self._pending.get(name)
            if pending is None:
                refusal = self._refuse_new(name)
                if refusal is not None:
                    return refusal
                pending = self._start(name)
        pending.done.wait(max(0.0, pending.started + self._timeout_s - self._clock()))
        with self._lock:
            if name not in self._cache:  # tenggat lewat: blokir dan ingat (cache negatif)
                self._cache[name] = blocked(name, "did not resolve in time")
                if self._pending.get(name) is pending:
                    del self._pending[name]
            return self._cache[name]

    def _refuse_new(self, name: str) -> ResearchError | None:
        if len(self._cache) + len(self._pending) >= self._max_hosts:
            return blocked(name, f"exceeds the per-session limit of {self._max_hosts} hosts")
        if self._running >= self._max_inflight:
            return blocked(name, "waits behind too many slow DNS lookups")
        return None

    def _start(self, name: str) -> _Pending:
        pending = _Pending(self._clock())
        self._pending[name] = pending
        self._running += 1
        worker = threading.Thread(
            target=self._work, args=(name, pending), name="taos-dns", daemon=True
        )
        worker.start()
        return pending

    def _work(self, name: str, pending: _Pending) -> None:
        outcome = _resolve(self._resolver, name)
        with self._lock:
            self._running -= 1
            self._cache.setdefault(name, outcome)  # hasil terlambat tidak menimpa blokir tenggat
            if self._pending.get(name) is pending:
                del self._pending[name]
        pending.done.set()


def _resolve(resolver: Resolver, name: str) -> Outcome:
    try:
        found = [a.split("%", 1)[0] for a in resolver(name)]
        addresses = tuple(dict.fromkeys(str(ipaddress.ip_address(a)) for a in found))
    except (OSError, ValueError):
        return ResearchError("upstream_error", f"cannot resolve {name}")
    if not addresses:
        return ResearchError("upstream_error", f"cannot resolve {name}")
    return addresses
