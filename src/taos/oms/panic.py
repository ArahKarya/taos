"""Penegakan kill switch di proses yang berjalan (S3, NFR-03: <= 5 detik).

- `kill`: order baru ditolak oleh R1; order penambah posisi yang masih aktif dibatalkan; stop
  proteksi (reduce_only) dipertahankan.
- `panic`: semua order dibatalkan dan semua posisi ditutup market dengan `origin=operator`, yang
  melewati R4/R7/R13 (FR-RISK-07) sehingga tetap jalan walaupun feed harga macet.

`apply()` idempoten dan aman dipanggil berulang (poller memanggilnya tiap <= 1 detik).
"""

import logging
import threading
from dataclasses import dataclass

from taos.oms.oms import Oms
from taos.risk.snapshot import KillMode

_log = logging.getLogger("taos.killswitch")
POLL_INTERVAL_S = 1


@dataclass(frozen=True)
class Enforcement:
    mode: KillMode | None
    cancelled: int
    closed: int


def enforce(oms: Oms) -> Enforcement:
    """Tegakkan status kill switch saat ini untuk venue OMS ini."""
    with oms.lock:
        mode = oms.killswitch.state().active_for(oms.venue.name)
        if mode is None:
            return Enforcement(None, 0, 0)
        if mode == "panic":
            # Order yang belum pasti bisa sudah terisi di venue: selesaikan dulu agar posisinya
            # ikut ditutup (review silang B15).
            oms.resolve_uncertain(oms.venue.name)
            _safe_sync(oms)
        # Stop proteksi tidak dibatalkan di sini: penutupan panic membatalkannya sendiri tepat
        # sebelum order tutup dikirim, dan memasangnya lagi jika penutupan gagal.
        cancelled = _cancel_opening(oms)
        closed = _close_all(oms) if mode == "panic" else 0
        return Enforcement(mode, cancelled, closed)


def _safe_sync(oms: Oms) -> None:
    try:
        oms.sync()
    except Exception:
        _log.exception("sync before panic failed")


def _cancel_opening(oms: Oms) -> int:
    count = 0
    for record in oms.journal.active_orders(oms.venue.name):
        if record.status == "SUBMITTING" or record.reduce_only:
            continue  # belum pasti: rekonsiliasi; reduce_only: stop proteksi dipertahankan
        try:
            ack = oms.cancel(record.client_order_id)
        except Exception:
            _log.exception("cancel %s failed", record.client_order_id)
            continue
        count += int(ack.accepted)
    return count


def _close_all(oms: Oms) -> int:
    closed = 0
    for position in oms.journal.positions():
        if position.venue != oms.venue.name or position.qty == 0:
            continue
        try:
            result = oms.close_position(
                position.venue, position.symbol, origin="operator", reason="operator panic"
            )
        except Exception:
            # Satu simbol yang gagal tidak boleh menghentikan penutupan simbol lain.
            _log.exception("panic close raised for %s", position.symbol)
            continue
        if result is not None and result.accepted:
            closed += 1
        else:
            _log.error(
                "panic close failed for %s: %s",
                position.symbol,
                result.reason if result else "nothing closable",
            )
    return closed


def open_positions(oms: Oms) -> int:
    with oms.lock:
        return sum(1 for p in oms.journal.positions() if p.venue == oms.venue.name and p.qty != 0)


class KillSwitchMonitor:
    """Thread yang menegakkan kill switch yang diubah dari luar proses (CLI, gateway)."""

    def __init__(self, oms: Oms, *, interval_s: int = POLL_INTERVAL_S) -> None:
        self._oms = oms
        self._interval = interval_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="taos-killswitch", daemon=True)
        self._thread.start()

    def stop(self, timeout_s: int = 5) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout_s)
        self._thread = None

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                enforce(self._oms)
            except Exception:
                _log.exception("kill switch enforcement failed")
            self._stop.wait(self._interval)
