"""PRD 8.3 butir 5: jam sistem bergeser > 5 detik dari jam venue -> kill switch.

Raspberry Pi tidak punya RTC: setelah boot tanpa NTP jamnya bisa melenceng jauh, sehingga hari
WIB R15, umur harga R4, dan batas waktu stop guardian semuanya salah. Pemeriksaan ini berkala
(bukan per order) dan hanya memicu dari pengukuran:

- satu pengukuran = jam server dibandingkan dengan titik tengah request (latensi dibagi dua);
  round trip negatif (jam lokal melompat mundur) atau lebih lama dari ambang -> dibuang;
- fetch gagal/aneh/lewat `fetch_timeout_s` = tidak ada data: tidak menghitung dan tidak mereset;
- pemicu = selisih > ambang pada 2 pengukuran beruntun; pengukuran baik mereset hitungan;
- selama kill switch global aktif hitungan direset, jadi setelah resume operator dibutuhkan dua
  pengukuran baru sebelum terkunci lagi.

Request jam venue berjalan di LUAR lock profil, di satu thread pekerja dengan batas waktu pendek
(review B15, M2): endpoint yang macet (timeout CCXT ~10 s) tidak boleh menahan guardian, submit,
atau exit. Request yang masih menggantung tidak ditumpuk; putaran berikutnya dilewati. Lock hanya
diambil untuk membaca status kill switch dan mengaktifkannya. Endpoint ini publik dan hanya membaca
(`GET /api/v3/time`), sekali per menit, jadi tidak menyentuh state order venue.

Venue tanpa jam server yang andal (paper, Hyperliquid, Solana) tidak diperiksa: `server_clock_of`
mengembalikan None dan runtime melaporkannya sebagai "not checked".
"""

import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import datetime, timedelta

from taos.oms.oms import SYSTEM_ACTOR, Oms
from taos.oms.periodic import Periodic, utcnow
from taos.venues.base import ServerClock, Venue
from taos.venues.shadow import ShadowVenue

_log = logging.getLogger("taos.oms")
MAX_CLOCK_DRIFT_S = 5
CLOCK_CHECK_INTERVAL_S = 60
CONSECUTIVE_DRIFTS = 2
FETCH_TIMEOUT_S = 3
CLOCK_DRIFT_TRIGGER = "clock_drift"
_ZERO = timedelta(0)


def server_clock_of(venue: Venue) -> Callable[[], datetime] | None:
    """Sumber jam server venue, atau None bila venue tidak punya (pemeriksaan dilewati)."""
    target: object = venue.live if isinstance(venue, ShadowVenue) else venue
    return target.server_time if isinstance(target, ServerClock) else None


class ClockDriftMonitor(Periodic):
    def __init__(  # noqa: PLR0913 - keyword-only, injeksi test
        self,
        oms: Oms,
        server_time: Callable[[], datetime],
        *,
        max_drift_s: int = MAX_CLOCK_DRIFT_S,
        interval_s: int = CLOCK_CHECK_INTERVAL_S,
        clock: Callable[[], datetime] = utcnow,
        check_interval_s: int = 1,
        fetch_timeout_s: float = FETCH_TIMEOUT_S,
    ) -> None:
        super().__init__(
            "taos-clock", interval_s=interval_s, clock=clock, check_interval_s=check_interval_s
        )
        self._oms = oms
        self._server_time = server_time
        self._max = timedelta(seconds=max_drift_s)
        self._timeout = fetch_timeout_s
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="taos-clock-fetch")
        self._pending: Future[datetime] | None = None
        self._streak = 0

    @property
    def max_drift(self) -> timedelta:
        return self._max

    def stop(self, timeout_s: int = 10) -> None:
        super().stop(timeout_s)
        # Request yang menggantung tidak ditunggu; pekerjanya selesai saat timeout klien venue.
        self._pool.shutdown(wait=False, cancel_futures=True)

    def tick(self) -> timedelta | None:
        """Selisih terukur (server - lokal) bila putaran ini mengukur, selain itu None."""
        if not self._due():
            return None
        drift = self._measure()
        if drift is not None:
            with self._oms.lock:  # hanya keputusan; request venue sudah selesai di luar lock
                self._judge(drift)
        return drift

    def _measure(self) -> timedelta | None:
        started = self._clock()
        server = self._fetch()
        finished = self._clock()
        if server is None:
            return None
        if server.tzinfo is None:
            _log.warning("venue clock returned a naive timestamp; drift not measured")
            return None
        round_trip = finished - started
        if round_trip < _ZERO or round_trip > self._max:
            _log.warning("venue clock round trip %ss unusable; drift not measured", round_trip)
            return None
        return server - (started + round_trip / 2)

    def _fetch(self) -> datetime | None:
        if self._pending is not None and not self._pending.done():
            _log.warning("previous venue clock request still running; drift not measured")
            return None
        try:
            self._pending = self._pool.submit(self._server_time)
            return self._pending.result(timeout=self._timeout)
        except FutureTimeoutError:
            _log.warning("venue clock did not answer within %ss; drift not measured", self._timeout)
        except Exception as exc:
            _log.warning("venue clock unavailable (%s); drift not measured", type(exc).__name__)
        return None

    def _judge(self, drift: timedelta) -> None:
        oms = self._oms
        if oms.killswitch.state().global_mode is not None:
            self._streak = 0  # sudah terkunci; setelah resume dibutuhkan pengukuran baru
            return
        self._streak = self._streak + 1 if abs(drift) > self._max else 0
        if self._streak < CONSECUTIVE_DRIFTS:
            return
        _log.error(
            "system clock is %ss off the %s clock (limit %ss); kill switch on",
            drift.total_seconds(), oms.venue.name, self._max.total_seconds(),
        )  # fmt: skip
        oms.killswitch.activate(mode="kill", trigger=CLOCK_DRIFT_TRIGGER, actor=SYSTEM_ACTOR)
        self._streak = 0
