"""PRD 8.3 butir 5: jam sistem bergeser > 5 detik dari jam venue -> kill switch.

Raspberry Pi tidak punya RTC: setelah boot tanpa NTP jamnya bisa melenceng jauh, sehingga hari
WIB R15, umur harga R4, dan batas waktu stop guardian semuanya salah. Pemeriksaan ini berkala
(bukan per order) dan hanya memicu dari pengukuran:

- satu pengukuran = jam server dibandingkan dengan titik tengah request (latensi dibagi dua);
  round trip yang lebih lama dari ambang membuat selisihnya tak bisa dipercaya -> dibuang;
- fetch gagal/aneh = tidak ada data: tidak menghitung dan tidak mereset;
- pemicu = selisih > ambang pada 2 pengukuran beruntun; pengukuran baik mereset hitungan;
- selama kill switch global aktif hitungan direset, jadi setelah resume operator dibutuhkan dua
  pengukuran baru sebelum terkunci lagi.

Venue tanpa jam server yang andal (paper, Hyperliquid, Solana) tidak diperiksa: `server_clock_of`
mengembalikan None dan runtime melaporkannya sebagai "not checked".
"""

import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from taos.oms.oms import SYSTEM_ACTOR, Oms
from taos.oms.periodic import Periodic, utcnow
from taos.venues.base import ServerClock, Venue
from taos.venues.shadow import ShadowVenue

_log = logging.getLogger("taos.oms")
MAX_CLOCK_DRIFT_S = 5
CLOCK_CHECK_INTERVAL_S = 60
CONSECUTIVE_DRIFTS = 2
CLOCK_DRIFT_TRIGGER = "clock_drift"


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
    ) -> None:
        super().__init__(
            "taos-clock", interval_s=interval_s, clock=clock, check_interval_s=check_interval_s
        )
        self._oms = oms
        self._server_time = server_time
        self._max = timedelta(seconds=max_drift_s)
        self._streak = 0

    @property
    def max_drift(self) -> timedelta:
        return self._max

    def tick(self) -> timedelta | None:
        """Selisih terukur (server - lokal) bila putaran ini mengukur, selain itu None."""
        if not self._due():
            return None
        # Lock profil: semua akses venue lewat lock ini (Oms.lock). Lock diambil sebelum jam
        # lokal dibaca, jadi menunggu lock tidak ikut terhitung sebagai latensi.
        with self._oms.lock:
            drift = self._measure()
            if drift is not None:
                self._judge(drift)
        return drift

    def _measure(self) -> timedelta | None:
        started = self._clock()
        try:
            server = self._server_time()
        except Exception as exc:
            _log.warning("venue clock unavailable (%s); drift not measured", type(exc).__name__)
            return None
        finished = self._clock()
        if server.tzinfo is None:
            _log.warning("venue clock returned a naive timestamp; drift not measured")
            return None
        round_trip = finished - started
        if round_trip > self._max:
            _log.warning("venue clock round trip %ss too slow to measure drift", round_trip)
            return None
        return server - (started + round_trip / 2)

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
