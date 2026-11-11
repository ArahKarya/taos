"""Tugas berkala di thread daemon: dipakai loop sinkron dan rekonsiliasi OMS."""

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

_log = logging.getLogger("taos.oms")


def utcnow() -> datetime:
    return datetime.now(UTC)


class Periodic:
    """`tick()` menjalankan `_work` bila interval sudah lewat; thread memanggil tick tiap detik."""

    def __init__(
        self,
        name: str,
        *,
        interval_s: int,
        clock: Callable[[], datetime] = utcnow,
        check_interval_s: int = 1,
    ) -> None:
        self._name = name
        self._interval = timedelta(seconds=interval_s)
        self._clock = clock
        self._check = check_interval_s
        self._last: datetime | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _due(self) -> bool:
        now = self._clock()
        # Jam mundur (Pi tanpa RTC, NTP mengoreksi): `now < last` dianggap jatuh tempo, bukan
        # menunggu sampai jam lama terlewati lagi (bisa berjam-jam tanpa rekonsiliasi/dead-man).
        elapsed = None if self._last is None else now - self._last
        if elapsed is not None and timedelta(0) <= elapsed < self._interval:
            return False
        # Dicatat sebelum mencoba: kegagalan berulang dicoba lagi per interval, bukan tiap detik.
        self._last = now
        return True

    def start(self) -> None:
        if self.alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name=self._name, daemon=True)
        self._thread.start()

    def stop(self, timeout_s: int = 10) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout_s)
            if self._thread.is_alive():
                # Masih di tengah panggilan venue: referensi disimpan agar start() tidak membuat
                # thread kedua (review #64, L4).
                _log.warning("%s did not stop within %ss", self._name, timeout_s)
                return
        self._thread = None

    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def tick(self) -> object:
        raise NotImplementedError

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                # Thread tidak boleh mati diam-diam: catat dan coba lagi di interval berikutnya.
                _log.exception("%s failed", self._name)
            self._stop.wait(self._check)
