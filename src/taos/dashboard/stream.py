"""`GET /api/v1/stream` (U1): Server-Sent Events `overview` per profil + `heartbeat`.

Terbatas: kuota stream sendiri di `BoundedServer`, umur maksimum per stream (lalu `bye`, browser
menyambung ulang sendiri), berhenti bersih saat server shutdown, dan klien yang berhenti membaca
diputus oleh timeout tulis socket. Sesi cookie diperiksa ulang tiap tick: sesi kedaluwarsa = `bye`.
"""

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from taos.dashboard.api import profile_result
from taos.dashboard.apictx import Query
from taos.dashboard.apijson import ApiError, dumps, error_body, iso

if TYPE_CHECKING:
    from taos.dashboard.app import DashboardApp

RETRY_MS = 5000


@dataclass(frozen=True)
class StreamSettings:
    # Bilangan bulat: nilainya ikut dikirim di JSON (`/session`, `hello`), dan JSON API tanpa float.
    interval_s: int = 5
    heartbeat_s: int = 15
    max_duration_s: int = 900
    max_streams: int = 4
    max_streams_per_ip: int = 2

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
    clock: Callable[[], float] = time.monotonic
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

    def run(self) -> None:
        settings = self.app.stream
        profiles = self.profiles()
        self.write(f"retry: {RETRY_MS}\n\n".encode())
        self.event("hello", {"profiles": list(profiles), "interval_s": settings.interval_s,
                             "heartbeat_s": settings.heartbeat_s,
                             "max_duration_s": settings.max_duration_s})  # fmt: skip
        start = self.clock()
        next_overview, next_beat = start, start + settings.heartbeat_s
        while True:
            reason = self._stop_reason(start)
            if reason is not None:
                self.event("bye", {"reason": reason})
                return
            now = self.clock()
            if now >= next_overview:
                self._overviews(self.profiles())
                next_overview = now + settings.interval_s
            if now >= next_beat:
                self.event("heartbeat", {"server_time": iso(self.app.clock())})
                next_beat = now + settings.heartbeat_s
            wait = max(min(next_overview, next_beat) - self.clock(), 0.0)
            self.closing.wait(min(wait, settings.interval_s))

    def _stop_reason(self, start: float) -> str | None:
        if self.closing.is_set():
            return "shutdown"
        if not self.profiles():
            return "unauthorized"
        if self.clock() - start >= self.app.stream.max_duration_s:
            return "max_duration"
        return None


def busy_body() -> bytes:
    error = ApiError(503, "stream_busy", "too many open streams; poll /overview instead")
    return json.dumps(error_body(error)).encode("utf-8")
