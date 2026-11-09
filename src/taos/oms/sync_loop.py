"""Sinkron OMS berkala di `taos run` (#58).

`oms.sync()` menarik fill, memperbarui status order, dan memasang ulang stop yang hilang. Sinkron
ini juga yang memperbarui waktu verifikasi stop native; tanpa itu guardian menganggap stop tidak
terverifikasi dan menutup posisi setelah `stop_attach_timeout_s`. Karena itu intervalnya dijaga
jauh di bawah batas tersebut (maks. 3 detik, sepertiga batas waktu).

Paper venue tidak punya mesin pencocok sendiri: `before_sync` (= `process_market`) memicu stop dan
mengisi limit sebelum fill ditarik.
"""

import logging
from collections.abc import Callable
from datetime import datetime

from taos.oms.oms import Oms
from taos.oms.periodic import Periodic, utcnow

_log = logging.getLogger("taos.oms")
MAX_SYNC_INTERVAL_S = 3


def sync_interval_s(stop_attach_timeout_s: int) -> int:
    return max(1, min(MAX_SYNC_INTERVAL_S, stop_attach_timeout_s // 3))


class SyncLoop(Periodic):
    def __init__(
        self,
        oms: Oms,
        *,
        interval_s: int = MAX_SYNC_INTERVAL_S,
        clock: Callable[[], datetime] = utcnow,
        before_sync: Callable[[], None] | None = None,
    ) -> None:
        super().__init__("taos-sync", interval_s=interval_s, clock=clock)
        self._oms = oms
        self._before = before_sync

    def tick(self) -> bool:
        if not self._due():
            return False
        if self._before is not None:
            try:
                with self._oms.lock:  # paper venue berbagi koneksi journal: serialkan dengan OMS
                    self._before()
            except Exception:
                # Verifikasi stop tetap jalan walau pencocokan paper gagal (review #64, M1).
                _log.exception("paper market processing failed")
        return self._oms.quick_sync()
