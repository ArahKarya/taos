"""Dead-man switch venue (F6L-3, B40, FR-VEN-07): heartbeat `scheduleCancel` berkala.

Tiap `interval_s` tenggat pembatalan dimajukan ke `sekarang + deadline_s`. Bila proses atau
jaringan mati, venue membatalkan order terbuka saat tenggat lewat, jadi order pembuka tidak
tertinggal tanpa pengawas. Memperbarui tenggat sebelum lewat tidak dihitung sebagai pemicu, jadi
batas harian venue (jumlah pemicu per hari) hanya terpakai saat TAOS benar-benar putus.

Asumsi (belum terbukti di testnet, F6L-4): Hyperliquid ikut membatalkan order trigger (stop
proteksi). Karena itu OMS memasang ulang stop dari journal begitu status batal terlihat (sync dan
rekonsiliasi saat startup), dan order pembuka ditahan sampai setiap posisi punya stop hidup.

Kegagalan heartbeat hanya peringatan: loop ini tidak memegang lock OMS dan tidak pernah
menghentikan loop trading. Tenggat yang terlewat tanpa diperbarui dicatat ERROR sekali. Tidak ada
lock tambahan di adapter: `incrementing_nonce()` CCXT sudah memakai `lock_last_nonce`, dan
Hyperliquid menerima nonce unik yang tiba tidak berurutan dalam jendelanya, jadi order tidak perlu
menunggu heartbeat yang lambat (review #124).

Shutdown bersih MENGHAPUS jadwal (`schedule_cancel(None)`): operator yang sengaja menghentikan
TAOS mengharapkan stop proteksi tetap hidup di venue ("Open positions keep their protective
stops"). Bila jadwal dibiarkan, venue membatalkan semua order termasuk stop beberapa menit
setelah shutdown dan posisi telanjang sampai TAOS jalan lagi. Crash/mati listrik tidak sempat
menghapus jadwal; itulah kasus yang memang dijaga dead-man switch. Sebelum menghapus jadwal, order
pembuka yang masih terbuka dibatalkan lewat OMS (`guard`): `runtime.close` juga berjalan saat
exception, dan entry yang tertinggal tanpa pengawas justru yang dicegah dead-man. Bila pembatalan
gagal atau tidak pasti, jadwal DIBIARKAN terpasang (venue yang membatalkannya) dan dicatat.
"""

import logging
import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Protocol, runtime_checkable

from taos.config.schema import VenueConfig
from taos.oms.oms import Oms
from taos.oms.periodic import Periodic, utcnow
from taos.oms.state_machine import TERMINAL
from taos.venues.base import VenueCapabilities, VenueError

_log = logging.getLogger("taos.deadman")
MIN_DEADLINE_S = 5  # batas Hyperliquid: tenggat minimal 5 detik ke depan
ALERT_AFTER_FAILURES = 3  # notifikasi operator setelah kegagalan heartbeat beruntun ini (#126)


class _Capable(Protocol):
    def capabilities(self) -> VenueCapabilities: ...


@runtime_checkable
class ScheduleCancelVenue(Protocol):
    name: str

    def schedule_cancel(self, deadline: datetime | None) -> None: ...


def dead_man_for(
    venue: _Capable,
    config: VenueConfig,
    *,
    clock: Callable[[], datetime] = utcnow,
    notify: Callable[[str], None] | None = None,
) -> "DeadManLoop | None":
    """Loop hanya untuk venue yang membatalkan order saat putus DAN punya `schedule_cancel`."""
    if not venue.capabilities().cancel_on_disconnect:
        return None
    if not isinstance(venue, ScheduleCancelVenue):
        return None
    return DeadManLoop(
        venue,
        interval_s=config.dead_man_interval_s,
        deadline_s=config.dead_man_deadline_s,
        clock=clock,
        notify=notify,
    )


class DeadManLoop(Periodic):
    def __init__(  # noqa: PLR0913 - semua keyword-only selain venue
        self,
        venue: ScheduleCancelVenue,
        *,
        interval_s: int,
        deadline_s: int,
        clock: Callable[[], datetime] = utcnow,
        check_interval_s: int = 1,
        notify: Callable[[str], None] | None = None,
    ) -> None:
        if interval_s <= 0 or deadline_s < MIN_DEADLINE_S or interval_s >= deadline_s:
            raise ValueError(
                f"dead-man timing must satisfy 0 < interval < deadline and deadline >="
                f" {MIN_DEADLINE_S} s (got interval {interval_s} s, deadline {deadline_s} s)"
            )
        super().__init__(
            "taos-deadman", interval_s=interval_s, clock=clock, check_interval_s=check_interval_s
        )
        self._venue = venue
        self.interval_s = interval_s
        self.deadline_s = deadline_s
        self._deadline = timedelta(seconds=deadline_s)
        self._now = clock
        self._lock = threading.Lock()
        self.armed_until: datetime | None = None
        self._attempted = False  # heartbeat pernah dikirim (diterima atau tidak pasti)
        self._before_clear: Callable[[], bool] | None = None
        self._failures = 0
        self._lapse_reported = False
        self._notify_hook = notify
        self._alerted = False  # operator sudah diberi tahu episode gagal ini

    def guard(self, cancel_entries: Callable[[], bool]) -> None:
        """Dipanggil sebelum jadwal dihapus; False/exception = jadwal dibiarkan terpasang."""
        self._before_clear = cancel_entries

    def tick(self) -> bool | None:
        return self.beat() if self._due() else None

    def beat(self) -> bool:
        """Satu heartbeat; True bila tenggat baru diterima venue. Tidak pernah melempar."""
        with self._lock:
            if self._stop.is_set():
                return False  # sudah dihentikan: jangan pasang ulang jadwal sesudah disarm
            now = self._now()
            self._attempted = True
            try:
                self._venue.schedule_cancel(now + self._deadline)
            except Exception as exc:
                self._failed(now, exc)
                return False
            if self._failures:
                _log.warning("dead-man heartbeat on %s recovered after %d failure(s)",
                             self._venue.name, self._failures)  # fmt: skip
            if self._alerted:
                self._notify(f"✅ Dead-man switch {self._venue.name} pulih setelah"
                             f" {self._failures} kali gagal; tenggat diperbarui.")  # fmt: skip
                self._alerted = False
            self.armed_until = now + self._deadline
            self._failures = 0
            self._lapse_reported = False
            return True

    def _failed(self, now: datetime, exc: Exception) -> None:
        self._failures += 1
        if self._failures == ALERT_AFTER_FAILURES:
            # Satu blip jaringan tidak perlu membangunkan operator; 3x beruntun perlu.
            self._alerted = True
            self._notify(f"⚠️ Dead-man switch {self._venue.name}: heartbeat gagal"
                         f" {self._failures} kali beruntun ({type(exc).__name__}). Order masih"
                         " aman sampai tenggat; cek koneksi Pi ke venue.")  # fmt: skip
        _log.warning("dead-man heartbeat failed on %s (%d in a row): %s: %s", self._venue.name,
                     self._failures, type(exc).__name__, exc)  # fmt: skip
        lapsed = self.armed_until is not None and now >= self.armed_until
        if lapsed and not self._lapse_reported:
            self._lapse_reported = True
            self._alerted = True
            self._notify(f"🚨 Tenggat dead-man switch {self._venue.name} terlewat: venue"
                         " kemungkinan sudah membatalkan semua order, termasuk stop proteksi."
                         " TAOS memasang ulang stop begitu venue menjawab lagi.")  # fmt: skip
            _log.error(
                "dead-man deadline %s passed without renewal on %s: the venue has probably"
                " cancelled every open order, including protective stops; they are re-placed"
                " from the journal as soon as the venue answers again",
                self.armed_until, self._venue.name,
            )  # fmt: skip

    def _notify(self, text: str) -> None:
        """Notifikasi operator (outbox Telegram); gagal = log, heartbeat tidak terganggu.
        Hanya jenis exception yang disebut: pesan mentah venue tidak pernah dikirim (#126)."""
        if self._notify_hook is None:
            return
        try:
            self._notify_hook(text)
        except Exception:
            _log.exception("dead-man notice could not be queued")

    def stop(self, timeout_s: int = 10) -> None:
        super().stop(timeout_s)
        self.disarm()

    def disarm(self) -> None:
        """Hapus jadwal pembatalan (shutdown bersih); gagal = dicatat, tidak dilempar."""
        with self._lock:
            if not self._attempted:
                return
            if not self._entries_cancelled():
                _log.warning(
                    "resting entry orders on %s could not be cancelled; the dead-man schedule is"
                    " left armed so the venue cancels them (protective stops included) at %s",
                    self._venue.name, self.armed_until,
                )  # fmt: skip
                return
            try:
                self._venue.schedule_cancel(None)
            except Exception as exc:
                _log.warning(
                    "clearing the dead-man schedule on %s failed (%s: %s); the venue will cancel"
                    " all open orders, including protective stops, at %s unless TAOS restarts",
                    self._venue.name, type(exc).__name__, exc, self.armed_until,
                )  # fmt: skip
                return
            _log.info("dead-man schedule on %s cleared on shutdown", self._venue.name)
            self.armed_until = None
            self._attempted = False

    def _entries_cancelled(self) -> bool:
        if self._before_clear is None:
            return True
        try:
            return self._before_clear()
        except Exception:
            _log.exception("cancelling entry orders on %s failed", self._venue.name)
            return False


def cancel_open_entries(oms: Oms) -> bool:
    """Batalkan order pembuka (non reduce-only) yang masih aktif; stop proteksi dibiarkan.

    True hanya bila setiap order itu pasti tidak terbuka lagi. Order SUBMITTING (status tidak
    pasti) atau pembatalan yang gagal = False, sehingga jadwal dead-man tidak dihapus.
    """
    certain = True
    with oms.lock:
        for record in oms.journal.active_orders(oms.venue.name):
            if record.reduce_only:
                continue
            if record.status == "SUBMITTING":
                certain = False
                continue
            try:
                ack = oms.cancel(record.client_order_id)
            except VenueError as exc:
                _log.warning("cancelling entry %s failed: %s", record.client_order_id, exc)
                certain = False
                continue
            if not ack.accepted and ack.status not in TERMINAL:
                certain = False
    return certain
