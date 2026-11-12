"""Bacaan dari daemon `taos run` lewat socket RPC profil, HANYA metode baca (U1, B58).

Dashboard tidak punya internet (unit systemd `IPAddressDeny=any`), jadi data yang hanya dipegang
daemon (quote feed, cache candle `market.duckdb` yang dikunci penulisnya) diminta lewat RPC.
Penjaga:
- allowlist metode: `kill`/`panic`/`resume`/`reconcile` tidak bisa dipanggil dari dashboard;
- paling banyak SATU panggilan per profil sekaligus, ditambah cache singkat: dashboard tidak
  pernah memakai lebih dari satu dari 8 slot RPC daemon, jadi `taos kill` tetap terlayani;
- timeout pendek; daemon mati/macet = `DaemonReadError`, tidak pernah data karangan.
"""

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from taos.config.profile import ProfilePaths
from taos.rpc.client import DaemonUnavailableError, NoDaemonError, RemoteError, call
from taos.rpc.server import socket_path

READ_METHODS = frozenset({"market", "candles"})
RPC_TIMEOUT_S = 2.0
BACKOFF_S = 15.0  # daemon gagal/timeout: profil itu tidak ditanya lagi selama ini
type Caller = Callable[..., dict[str, Any]]


class DaemonReadError(RuntimeError):
    """Daemon tidak bisa ditanya sekarang; pesannya aman ditampilkan."""


@dataclass
class DaemonReader:
    ttl_s: float = 5.0
    timeout_s: float = RPC_TIMEOUT_S
    caller: Caller = call
    clock: Callable[[], float] = time.monotonic
    _locks: dict[str, threading.Lock] = field(default_factory=dict[str, threading.Lock])
    _cache: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = field(
        default_factory=dict[tuple[str, str, str], tuple[float, dict[str, Any]]]
    )
    _guard: threading.Lock = field(default_factory=threading.Lock)
    _failed: dict[str, tuple[float, str]] = field(default_factory=dict[str, tuple[float, str]])

    def read(
        self,
        paths: ProfilePaths,
        method: str,
        params: Mapping[str, object] | None = None,
        *,
        ttl_s: float | None = None,
    ) -> dict[str, Any]:
        if method not in READ_METHODS:
            raise ValueError(f"rpc method {method!r} is not a dashboard read method")
        key = (paths.name, method, repr(sorted((params or {}).items())))
        lock = self._lock(paths.name)
        with lock:  # satu panggilan per profil; yang lain menunggu lalu memakai cache
            cached = self._cache.get(key)
            ttl = self.ttl_s if ttl_s is None else ttl_s
            if cached is not None and self.clock() - cached[0] < ttl:
                return cached[1]
            self._check_backoff(paths.name)
            try:
                result = self._call(paths, method, dict(params or {}))
            except DaemonReadError as exc:
                with self._guard:
                    self._failed[paths.name] = (self.clock(), str(exc))
                raise
            with self._guard:
                self._failed.pop(paths.name, None)
            with self._guard:
                self._prune()
                self._cache[key] = (self.clock(), result)
            return result

    def _check_backoff(self, name: str) -> None:
        with self._guard:
            failed = self._failed.get(name)
        if failed is None:
            return
        left = BACKOFF_S - (self.clock() - failed[0])
        if left > 0:
            raise DaemonReadError(f"{failed[1]} (not retried for {int(left) + 1}s)")

    def _lock(self, name: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(name, threading.Lock())

    def _prune(self) -> None:
        if len(self._cache) > 256:  # batas memori: entri tertua dibuang
            oldest = min(self._cache, key=lambda k: self._cache[k][0])
            del self._cache[oldest]

    def _call(self, paths: ProfilePaths, method: str, params: dict[str, object]) -> dict[str, Any]:
        try:
            return self.caller(socket_path(paths), method, params, timeout_s=self.timeout_s)
        except NoDaemonError:
            raise DaemonReadError("daemon is not running") from None
        except RemoteError as exc:
            raise DaemonReadError(f"daemon refused the request: {exc}") from None
        except DaemonUnavailableError as exc:
            raise DaemonReadError(f"daemon is not answering: {exc}") from None
