"""Stop guardian (FR-OMS-06): kode tanpa LLM yang menjaga stop posisi.

- Posisi dengan `stop_mode = guardian` ditutup saat harga (feed guardian sendiri, FR-MD-05)
  menyentuh stop, lewat `Oms.close_position` dengan origin `guardian` (jalur FR-RISK-07).
- Watchdog: posisi tanpa stop aktif lebih lama dari `stop_attach_timeout_s` langsung ditutup.
"""

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from taos.domain.types import Position
from taos.marketdata.feed import QuoteFeed
from taos.oms.oms import Oms
from taos.oms.state_machine import ACTIVE

_log = logging.getLogger("taos.guardian")
CHECK_INTERVAL_S = 1  # PRD: pemeriksaan <= 5 detik


def _utcnow() -> datetime:
    return datetime.now(UTC)


class StopGuardian:
    def __init__(
        self,
        oms: Oms,
        feed: QuoteFeed,
        *,
        stop_attach_timeout_s: int,
        clock: Callable[[], datetime] = _utcnow,
        interval_s: int = CHECK_INTERVAL_S,
    ) -> None:
        self._oms = oms
        self._feed = feed
        self._timeout = timedelta(seconds=stop_attach_timeout_s)
        self._clock = clock
        self._interval = interval_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def tick(self) -> None:
        # Lock profil yang sama dengan OMS: guardian dan submit tidak pernah berjalan bersamaan.
        with self._oms.lock:
            self._tick()

    def _tick(self) -> None:
        for position in self._oms.journal.positions():
            if position.qty <= 0:
                continue
            try:
                self._check(position)
            except Exception:
                _log.exception("guardian check failed for %s", position.symbol)

    def _check(self, position: Position) -> None:
        if position.stop_mode == "guardian" and position.stop_price is not None:
            self._watch_price(position)
        elif not self._has_active_native_stop(position):
            self._watchdog(position)

    def _watch_price(self, position: Position) -> None:
        assert position.stop_price is not None  # noqa: S101
        quote = self._feed.latest(position.symbol)
        if quote is None:
            _log.warning("guardian has no price for %s", position.symbol)
            return
        if quote.bid > position.stop_price:
            return
        self._oms.journal.guardian_event(position, "triggered", quote.bid)
        result = self._oms.close_position(
            position.venue, position.symbol, origin="guardian", reason="guardian stop hit"
        )
        event = "executed" if result is not None and result.accepted else "failed"
        self._oms.journal.guardian_event(position, event, quote.bid)

    def _has_active_native_stop(self, position: Position) -> bool:
        if position.stop_mode != "native":
            return False
        stop_id = self._oms.journal.stop_order_id(position.venue, position.symbol)
        record = self._oms.journal.order(stop_id) if stop_id else None
        return record is not None and record.status in ACTIVE

    def _watchdog(self, position: Position) -> None:
        opened = self._oms.journal.position_opened_at(position.venue, position.symbol)
        if opened is None or self._clock() - opened <= self._timeout:
            return
        _log.error(
            "position %s has no active stop for > %s; closing", position.symbol, self._timeout
        )
        self._oms.journal.guardian_event(position, "triggered", None)
        result = self._oms.close_position(
            position.venue, position.symbol, origin="guardian", reason="no active stop"
        )
        event = "executed" if result is not None and result.accepted else "failed"
        self._oms.journal.guardian_event(position, event, None)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="taos-guardian", daemon=True)
        self._thread.start()

    def stop(self, timeout_s: int = 5) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout_s)
        self._thread = None

    def _run(self) -> None:
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(self._interval)
