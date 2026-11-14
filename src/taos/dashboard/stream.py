"""`GET /api/v1/stream` (U1): Server-Sent Events `overview` per profil + `heartbeat`.

`?logs=<p>` (U2) menambah event `log`; `?activity=<p>` (Monitor Live) menambah event `activity`
(potongan cincin aktivitas daemon sejak kursor sesi ini, tiap `activity_interval_s`, hanya bila
ada yang berubah). Keduanya divalidasi sebelum stream dibuka dan memakai kuota stream yang sama.

Terbatas: kuota stream sendiri di `BoundedServer`, umur maksimum per stream (lalu `bye`, browser
menyambung ulang sendiri), berhenti bersih saat server shutdown, dan klien yang berhenti membaca
diputus oleh timeout tulis socket. Sesi cookie diperiksa ulang tiap tick: sesi kedaluwarsa = `bye`.
"""

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from taos.dashboard.api import profile_result
from taos.dashboard.apictx import Query
from taos.dashboard.apijson import ApiError, dumps, error_body, iso
from taos.dashboard.logfile import LogTail

if TYPE_CHECKING:
    from taos.dashboard.app import DashboardApp

RETRY_MS = 5000
CHECK_S = 0.25


@dataclass(frozen=True)
class StreamSettings:
    # Bilangan bulat: nilainya ikut dikirim di JSON (`/session`, `hello`), dan JSON API tanpa float.
    interval_s: int = 5
    heartbeat_s: int = 15
    max_duration_s: int = 900
    max_streams: int = 8  # stream punya kuota sendiri, di luar kuota koneksi biasa
    max_streams_per_ip: int = 4  # = 4 tab per perangkat
    # Monitor Live: satu bacaan RPC per stream per tick (daemon melayani paling banyak 2 bacaan
    # sekaligus; DaemonReader satu per profil), jadi 2 s x 8 stream tetap ringan untuk Pi.
    activity_interval_s: int = 2

    @property
    def hard_deadline_s(self) -> float:
        # Pengaman terakhir di server: loop stream sendiri berhenti di max_duration_s.
        return self.max_duration_s + 60


@dataclass
class StreamSession:
    app: "DashboardApp"
    profiles: Callable[[], tuple[str, ...]]  # () = sesi tidak berlaku lagi
    write: Callable[[bytes], None]
    closing: threading.Event
    gone: Callable[[], bool] = lambda: False  # klien menutup koneksi?
    clock: Callable[[], float] = time.monotonic
    log_tail: tuple[str, LogTail] | None = None  # U2: `?logs=<profil>`
    activity: "ActivityFeed | None" = None  # Monitor Live: `?activity=<profil>`
    _next_id: int = 0

    def event(self, name: str, data: object) -> None:
        self._next_id += 1
        payload = dumps(data).decode("utf-8")
        self.write(f"id: {self._next_id}\nevent: {name}\ndata: {payload}\n\n".encode())

    def _overviews(self, profiles: tuple[str, ...]) -> None:
        now = self.app.clock()
        for name in profiles:
            try:
                data, _meta = profile_result(self.app, name, "overview", Query({}), now)
                self.event("overview", {"profile": name, "overview": data})
            except ApiError as exc:
                self.event("overview", {"profile": name, **error_body(exc)})

    def _logs(self, profiles: tuple[str, ...]) -> None:
        if self.log_tail is None or self.log_tail[0] not in profiles:
            return
        name, tail = self.log_tail
        try:
            batch = tail.poll()
        except OSError:
            return  # berkas log tak terbaca sesaat: coba lagi di tick berikutnya
        if batch.records or batch.dropped or batch.rotated:
            lines = [r.json() for r in batch.records]
            self.event("log", {"profile": name, "lines": lines, "dropped": batch.dropped,
                               "rotated": batch.rotated})  # fmt: skip

    def _activity(self, profiles: tuple[str, ...]) -> None:
        feed = self.activity
        if feed is None or feed.profile not in profiles:
            return
        query = Query({"cursor": [feed.cursor]} if feed.cursor else {})
        try:
            data, _meta = profile_result(self.app, feed.profile, "activity", query,
                                         self.app.clock())  # fmt: skip
        except ApiError as exc:
            payload: dict[str, object] = {"profile": feed.profile, **error_body(exc)}
            if feed.changed(repr(payload), has_events=False):
                self.event("activity", payload)
            return
        found: dict[str, object] = cast("dict[str, object]", data) if isinstance(data, dict) else {}
        cursor = found.get("cursor")
        feed.cursor = cursor if isinstance(cursor, str) else feed.cursor
        state = repr({k: v for k, v in found.items() if k not in {"events", "cursor"}})
        if feed.changed(state, has_events=bool(found.get("events"))):
            self.event("activity", {"profile": feed.profile, **found})

    def run(self) -> None:
        settings = self.app.stream
        profiles = self.profiles()
        self.write(f"retry: {RETRY_MS}\n\n".encode())
        self.event("hello", {"profiles": list(profiles), "interval_s": settings.interval_s,
                             "heartbeat_s": settings.heartbeat_s,
                             "max_duration_s": settings.max_duration_s,
                             "logs": self.log_tail[0] if self.log_tail else None})  # fmt: skip
        start = self.clock()
        next_overview, next_beat = start, start + settings.heartbeat_s
        next_activity = start
        while True:
            reason = self._stop_reason(start)
            if reason is not None:
                self.event("bye", {"reason": reason})
                return
            now = self.clock()
            if now >= next_overview:
                self._overviews(self.profiles())
                self._logs(self.profiles())
                next_overview = now + settings.interval_s
            if self.activity is not None and now >= next_activity:
                self._activity(self.profiles())
                next_activity = now + settings.activity_interval_s
            if now >= next_beat:
                self.event("heartbeat", {"server_time": iso(self.app.clock())})
                next_beat = now + settings.heartbeat_s
            due = [next_overview, next_beat] + ([next_activity] if self.activity else [])
            wait = max(min(due) - self.clock(), 0.0)
            if self._sleep(min(wait, settings.interval_s)):
                return  # klien sudah pergi: slot stream langsung dilepas

    def _sleep(self, seconds: float) -> bool:
        """Tunggu sambil memeriksa putusnya klien tiap 0,25 s; True = klien pergi."""
        deadline = self.clock() + seconds
        while True:
            if self.gone():
                return True
            left = deadline - self.clock()
            if left <= 0 or self.closing.wait(min(left, CHECK_S)):
                return False

    def _stop_reason(self, start: float) -> str | None:
        if self.closing.is_set():
            return "shutdown"
        if not self.profiles():
            return "unauthorized"
        if self.clock() - start >= self.app.stream.max_duration_s:
            return "max_duration"
        return None


@dataclass
class ActivityFeed:
    """Kursor aktivitas satu stream; event hanya dikirim bila ada event baru atau keadaan
    (yang berjalan, jadwal, daemon) berubah."""

    profile: str
    cursor: str | None = None
    _last: str | None = None

    def changed(self, state: str, *, has_events: bool) -> bool:
        if not has_events and state == self._last:
            return False
        self._last = state
        return True


def busy_body() -> bytes:
    error = ApiError(503, "stream_busy", "too many open streams; poll /overview instead")
    return json.dumps(error_body(error)).encode("utf-8")
