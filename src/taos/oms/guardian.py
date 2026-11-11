"""Stop guardian (FR-OMS-06): kode tanpa LLM yang menjaga stop posisi.

- Posisi `stop_mode = guardian` ditutup saat harga di feed guardian sendiri (FR-MD-05) menyentuh
  stop, lewat `Oms.close_position` dengan origin `guardian` (jalur FR-RISK-07).
- Feed guardian yang basi lebih lama dari `stop_attach_timeout_s` berarti stop tidak bisa dijaga:
  posisi ditutup.
- Watchdog: posisi tanpa stop aktif yang valid lebih lama dari `stop_attach_timeout_s` ditutup.
  Waktunya dihitung sejak guardian pertama kali melihat posisi itu tidak terlindungi.
- Penutupan yang gagal mengaktifkan kill switch (`stop_failure`), lalu dicoba lagi di tick berikut.
"""

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from taos.domain.types import Position
from taos.marketdata.feed import QuoteFeed
from taos.oms.oms import SYSTEM_ACTOR, Oms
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
        self._unprotected_since: dict[str, datetime] = {}
        self._last_tick: datetime | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --- pemeriksaan -----------------------------------------------------------------------

    def tick(self) -> None:
        # Lock profil yang sama dengan OMS: guardian, submit, dan rekonsiliasi tidak pernah
        # berjalan bersamaan di koneksi DB yang sama.
        with self._oms.lock:
            positions = self._oms.journal.positions()
            seen: set[str] = set()
            for position in positions:
                if position.qty == 0:
                    continue
                seen.add(position.symbol)
                try:
                    self._check(position)
                except Exception:
                    _log.exception("guardian check failed for %s", position.symbol)
            for symbol in set(self._unprotected_since) - seen:
                del self._unprotected_since[symbol]

    def _check(self, position: Position) -> None:
        if position.stop_mode == "guardian" and position.stop_price is not None:
            self._watch_price(position)
            return
        if self._has_valid_native_stop(position):
            verified = self._stop_verified_at(position)
            if verified is not None and self._clock() - verified <= self._timeout:
                self._unprotected_since.pop(position.symbol, None)
                return
            # Stop tercatat aktif tapi venue tak bisa mengonfirmasi: anggap tidak ada.
            self._watchdog(position, "protective stop status unverified", since=verified)
            return
        self._watchdog(position, "no active stop")

    def _watch_price(self, position: Position) -> None:
        assert position.stop_price is not None  # noqa: S101
        quote = self._feed.latest(position.symbol)
        if quote is None or self._feed.is_stale(position.symbol, self._timeout):
            # Guardian buta: stop tidak bisa dijaga. Dihitung sejak harga terakhir diterima.
            _log.warning("guardian feed for %s is missing or stale", position.symbol)
            since = quote.source_ts if quote is not None else None
            self._watchdog(position, "guardian price feed is stale", since=since)
            return
        self._unprotected_since.pop(position.symbol, None)
        # Long keluar saat bid turun ke stop; short saat ask naik ke stop (B36).
        price = quote.ask if position.qty < 0 else quote.bid
        hit = price >= position.stop_price if position.qty < 0 else price <= position.stop_price
        if not hit:
            return
        self._oms.journal.guardian_event(position, "triggered", price)
        self._close(position, "guardian stop hit", price)

    def _has_valid_native_stop(self, position: Position) -> bool:
        if position.stop_mode != "native":
            return False
        stop_id = self._oms.journal.stop_order_id(position.venue, position.symbol)
        record = self._oms.journal.order(stop_id) if stop_id else None
        return record is not None and record.status in ACTIVE

    def _stop_verified_at(self, position: Position) -> datetime | None:
        stop_id = self._oms.journal.stop_order_id(position.venue, position.symbol)
        record = self._oms.journal.order(stop_id) if stop_id else None
        return self._oms.verified_at(record.client_order_id) if record else None

    def _watchdog(self, position: Position, reason: str, *, since: datetime | None = None) -> None:
        now = self._clock()
        start = self._unprotected_since.setdefault(position.symbol, since or now)
        if since is not None and since < start:
            start = self._unprotected_since[position.symbol] = since
        if now - start <= self._timeout:
            return
        _log.error(
            "position %s unprotected for > %s (%s); closing", position.symbol, self._timeout, reason
        )
        self._oms.journal.guardian_event(position, "triggered", None)
        self._close(position, reason, None)

    def _close(self, position: Position, reason: str, price: object) -> None:
        result = self._oms.close_position(
            position.venue, position.symbol, origin="guardian", reason=reason
        )
        if result is not None and result.accepted:
            self._oms.journal.guardian_event(position, "executed", None)
            self._unprotected_since.pop(position.symbol, None)
            return
        self._oms.journal.guardian_event(position, "failed", None)
        if self._oms.killswitch.state().global_mode is None:
            # PRD 8.3 butir 6: penutupan pengaman gagal; hentikan order baru, coba lagi tiap tick.
            self._oms.killswitch.activate(mode="kill", trigger="stop_failure", actor=SYSTEM_ACTOR)
        del price

    # --- thread ----------------------------------------------------------------------------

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

    def last_tick(self) -> datetime | None:
        """Akhir tick thread terakhir yang selesai; dibaca dead-man heartbeat (FR-SCH-06)."""
        return self._last_tick

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
                self._last_tick = self._clock()
            except Exception:
                # Thread guardian tidak boleh mati diam-diam: catat dan lanjutkan.
                _log.exception("guardian tick failed")
            self._stop.wait(self._interval)
