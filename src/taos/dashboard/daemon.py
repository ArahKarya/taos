"""Bacaan dari daemon `taos run` lewat socket UI profil `rpc-ui.sock` (U1 B58, U3 B60).

Dashboard tidak pernah menyambung ke socket RPC penuh (kill/panic/resume mentah): sejak U3 ia
berjalan sebagai user unix lain dan hanya socket UI (allowlist di daemon) yang terbuka untuknya.
Daemon lama tanpa socket UI = bacaan daemon 503 dengan alasan jelas, tanpa jatuh ke socket penuh.

Dashboard tidak punya internet (unit systemd `IPAddressDeny=any`), jadi data yang hanya dipegang
daemon (quote feed, cache candle `market.duckdb` yang dikunci penulisnya) diminta lewat RPC.
Penjaga:
- allowlist metode: `kill`/`panic`/`resume`/`reconcile` tidak bisa dipanggil dari dashboard;
- paling banyak SATU panggilan per profil sekaligus, ditambah cache singkat: dashboard tidak
  pernah memakai lebih dari satu dari 8 slot RPC daemon, jadi `taos kill` tetap terlayani;
- timeout pendek; daemon mati/macet = `DaemonReadError`, tidak pernah data karangan.
"""

import contextlib
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from taos.config.profile import ProfilePaths
from taos.rpc.client import DaemonUnavailableError, NoDaemonError, RemoteError, call
from taos.rpc.server import ui_socket_path
from taos.runtime import running_pid

READ_METHODS = frozenset({"market", "candles", "activity", "regime"})
RPC_TIMEOUT_S = 2.0
# `regime` mengambil candle dari bursa di daemon (tenggat total daemon 6 detik): timeout-nya
# sendiri di atas itu, dan kunci + backoff-nya terpisah dari bacaan hidup (market, candles,
# activity), supaya regime yang lambat tidak membekukan atau meracuni Monitor Live.
REGIME_TIMEOUT_S = 9.0
SLOW_METHODS = frozenset({"regime"})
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
        scope = f"{paths.name}:slow" if method in SLOW_METHODS else paths.name
        lock = self._lock(scope)
        with lock:  # satu panggilan per profil dan jalur; yang lain menunggu lalu memakai cache
            cached = self._cache.get(key)
            ttl = self.ttl_s if ttl_s is None else ttl_s
            if cached is not None and self.clock() - cached[0] < ttl:
                return cached[1]
            self._check_backoff(scope)
            try:
                result = self._call(paths, method, dict(params or {}))
            except DaemonReadError as exc:
                with self._guard:
                    self._failed[scope] = (self.clock(), str(exc))
                raise
            with self._guard:
                self._failed.pop(scope, None)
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
            timeout = (
                max(self.timeout_s, REGIME_TIMEOUT_S) if method in SLOW_METHODS else self.timeout_s
            )
            return self.caller(ui_socket_path(paths), method, params, timeout_s=timeout,
                               owner=daemon_owner(paths))  # fmt: skip
        except NoDaemonError:
            raise DaemonReadError(no_daemon_reason(paths)) from None
        except RemoteError as exc:
            raise DaemonReadError(f"daemon refused the request: {exc}") from None
        except DaemonUnavailableError as exc:
            raise DaemonReadError(f"daemon is not answering: {exc}") from None


NO_UI_SOCKET = "the running daemon has no UI socket (older TAOS); restart taos run"
DAEMON_DOWN = "daemon is not running"


def daemon_owner(paths: ProfilePaths) -> int:
    """uid user daemon = pemilik folder profil (dashboard berjalan sebagai user lain, U3)."""
    try:
        return paths.root.stat().st_uid
    except OSError:
        raise DaemonReadError(DAEMON_DOWN) from None


def no_daemon_reason(paths: ProfilePaths) -> str:
    """Tanpa socket UI: daemon lama (masih memegang lock profil) atau memang tidak berjalan."""
    return NO_UI_SOCKET if daemon_alive(paths) else DAEMON_DOWN


def daemon_alive(paths: ProfilePaths) -> bool:
    try:
        return running_pid(paths) is not None
    except OSError:
        return False


# --- U3 (B60): aksi tulis lewat socket UI -------------------------------------------------

ACTION_METHODS = frozenset({"ui.action", "ui.refusal", "ui.hello", "ui.config", "ui.promotion"})
# Panic menutup posisi di venue (jaringan): di atas batas CLI (PANIC_RPC_TIMEOUT_S = 20).
ACTION_TIMEOUT_S = {
    "panic": 25.0, "kill": 10.0, "resume": 10.0,
    # U5: commit/stage mengevaluasi ulang seluruh checklist (beberapa DB + doctor offline).
    "promote": 20.0, "promote-commit": 20.0, "demote": 10.0,
}  # fmt: skip
PROMOTION_TIMEOUT_S = 20.0
PROMOTION_BASELINES_TIMEOUT_S = 60.0  # buy & hold = unduh data pasar oleh daemon
DEFAULT_ACTION_TIMEOUT_S = 8.0
HELLO_TTL_S = 5.0


class DaemonActionError(RuntimeError):
    """Daemon tidak bisa dimintai aksi; `code` = kode mesin untuk UI."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class DaemonActions:
    """Pintu aksi ke daemon, terpisah dari kunci bacaan; satu aksi per profil sekaligus (klik
    ganda tidak menumpuk di daemon)."""

    caller: Caller = call
    clock: Callable[[], float] = time.monotonic
    _locks: dict[str, threading.Lock] = field(default_factory=dict[str, threading.Lock])
    _guard: threading.Lock = field(default_factory=threading.Lock)
    _hello: dict[str, tuple[float, dict[str, Any] | None]] = field(
        default_factory=dict[str, tuple[float, dict[str, Any] | None]]
    )

    def _call(
        self, paths: ProfilePaths, method: str, params: dict[str, object], timeout_s: float
    ) -> dict[str, Any]:
        if method not in ACTION_METHODS:
            raise ValueError(f"rpc method {method!r} is not a dashboard action method")
        try:
            owner = daemon_owner(paths)
            return self.caller(ui_socket_path(paths), method, params, timeout_s=timeout_s,
                               owner=owner)  # fmt: skip
        except DaemonReadError as exc:
            raise DaemonActionError("daemon_unavailable", str(exc)) from None
        except NoDaemonError:
            reason = no_daemon_reason(paths)
            code = "daemon_no_ui_socket" if reason == NO_UI_SOCKET else "daemon_unavailable"
            raise DaemonActionError(code, reason) from None
        except RemoteError as exc:
            raise DaemonActionError("daemon_unavailable", f"daemon refused: {exc}") from None
        except DaemonUnavailableError as exc:
            message = f"daemon is not answering: {exc}"
            raise DaemonActionError("daemon_unavailable", message) from None

    def hello(self, paths: ProfilePaths) -> dict[str, Any] | None:
        """`ui.hello` (cache 5 s); None = tidak ada socket UI / daemon tidak menjawab."""
        with self._guard:
            cached = self._hello.get(paths.name)
        if cached is not None and self.clock() - cached[0] < HELLO_TTL_S:
            return cached[1]
        try:
            found: dict[str, Any] | None = self._call(paths, "ui.hello", {}, 2.0)
        except DaemonActionError:
            found = None
        with self._guard:
            self._hello[paths.name] = (self.clock(), found)
        return found

    def config(self, paths: ProfilePaths) -> dict[str, Any] | None:
        """U4a `ui.config` (hash berjalan + boolean rahasia); None = daemon tidak menjawab."""
        try:
            return self._call(paths, "ui.config", {}, 2.0)
        except DaemonActionError:
            return None

    def act(self, paths: ProfilePaths, action: str, params: dict[str, object]) -> dict[str, Any]:
        timeout = ACTION_TIMEOUT_S.get(action, DEFAULT_ACTION_TIMEOUT_S)
        with self._guard:
            lock = self._locks.setdefault(paths.name, threading.Lock())
        if not lock.acquire(timeout=timeout):
            raise DaemonActionError("busy", "another action for this profile is still running")
        try:
            return self._call(paths, "ui.action", params, timeout)
        finally:
            lock.release()

    def promotion(self, paths: ProfilePaths, params: dict[str, object]) -> dict[str, Any]:
        """`ui.promotion` (U5): checklist dievaluasi daemon; tidak memakai kunci aksi profil."""
        slow = params.get("baselines") is True
        timeout = PROMOTION_BASELINES_TIMEOUT_S if slow else PROMOTION_TIMEOUT_S
        return self._call(paths, "ui.promotion", params, timeout)

    def refusal(self, paths: ProfilePaths, params: dict[str, object]) -> None:
        # Daemon tidak ada: penolakan tetap tercatat di log dashboard.
        with contextlib.suppress(DaemonActionError):
            self._call(paths, "ui.refusal", params, 2.0)
