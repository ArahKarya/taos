"""Snapshot PnL berkala ke `pnl_snapshots` (F2-10).

Snapshot ini adalah ekuitas awal hari untuk R15 dan puncak untuk R16, sekaligus kurva ekuitas
`taos report`. Tanpa snapshot, ekuitas awal hari sama dengan ekuitas sekarang, sehingga batas rugi
harian dan drawdown tidak pernah memicu kill switch.
"""

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from taos.oms.oms import Oms

_log = logging.getLogger("taos.oms")
PNL_INTERVAL_S = 60


def _utcnow() -> datetime:
    return datetime.now(UTC)


class PnlRecorder:
    def __init__(
        self,
        oms: Oms,
        *,
        interval_s: int = PNL_INTERVAL_S,
        clock: Callable[[], datetime] = _utcnow,
        check_interval_s: int = 1,
    ) -> None:
        self._oms = oms
        self._interval = timedelta(seconds=interval_s)
        self._clock = clock
        self._check = check_interval_s
        self._last: datetime | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def tick(self) -> None:
        now = self._clock()
        if self._last is not None and now - self._last < self._interval:
            return
        # Dicatat sebelum mencoba: kegagalan berulang dicoba lagi per interval, bukan tiap detik.
        self._last = now
        self._oms.record_pnl()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="taos-pnl", daemon=True)
        self._thread.start()

    def stop(self, timeout_s: int = 5) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout_s)
        self._thread = None

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                _log.exception("recording pnl snapshot failed")
            self._stop.wait(self._check)
