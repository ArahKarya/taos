"""Shutdown rapi yang jujur (FR-CLI-04).

Stop native tetap hidup di venue saat TAOS berhenti; stop yang dikelola stop guardian (venue
tanpa stop native: DEX, Indodax, paper tanpa `exchange`) **tidak**. Pesan shutdown memisahkan
keduanya dan memperingatkan operator, lewat terminal dan (bila notifikasi aktif) Telegram.
Pembatalan order pembuka opsional memakai jalur OMS yang sama dengan dead-man (`deadman.py`).
"""

import logging
from collections.abc import Callable, Sequence

from taos.deadman import cancel_open_entries
from taos.domain.types import Position
from taos.oms.oms import Oms

_log = logging.getLogger("taos.run")
NEUTRAL = "Stopped."


def open_positions(oms: Oms) -> tuple[Position, ...]:
    with oms.lock:
        return tuple(p for p in oms.journal.positions() if p.qty != 0)


def _describe(position: Position) -> str:
    stop = f"stop {position.stop_price}" if position.stop_price is not None else "no stop"
    return f"{position.venue} {position.symbol} qty {position.qty} ({stop})"


def _unprotected(positions: Sequence[Position]) -> list[Position]:
    return [p for p in positions if p.stop_mode != "native"]


def shutdown_lines(positions: Sequence[Position]) -> tuple[str, ...]:
    if not positions:
        return ("Stopped. No open positions.",)
    exposed = _unprotected(positions)
    if not exposed:
        return ("Stopped. Open positions keep their protective stops at the venue.",)
    lines = ["WARNING: these positions are protected only by the TAOS stop guardian (or have no"
             " stop); their stops are NOT active while TAOS is down:"]  # fmt: skip
    lines.extend(f"  {_describe(p)}" for p in exposed)
    native = [p for p in positions if p.stop_mode == "native"]
    if native:
        names = ", ".join(f"{p.venue} {p.symbol}" for p in native)
        lines.append(f"Positions with native stops keep them at the venue: {names}.")
    count = len(exposed)
    noun = "position is" if count == 1 else "positions are"
    lines.append(
        f"Stopped. {count} {noun} unprotected until TAOS runs again: restart it, or protect"
        " or close them on the venue."
    )
    return tuple(lines)


def notice_text(positions: Sequence[Position]) -> str | None:
    exposed = _unprotected(positions)
    if not exposed:
        return None
    listed = "; ".join(_describe(p) for p in exposed)
    return (
        f"⚠️ TAOS stopped. Guardian-managed stops are NOT active while TAOS is down: {listed}."
        " Restart TAOS, or protect or close these positions on the venue."
    )


class ShutdownWarning:
    """Diambil saat shutdown mulai (sebelum gateway/outbox berhenti); dicetak setelahnya."""

    def __init__(
        self,
        positions: Callable[[], Sequence[Position]],
        *,
        notify: Callable[[str], None] | None,
    ) -> None:
        self._positions = positions
        self._notify = notify
        self._lines: tuple[str, ...] = (NEUTRAL,)

    @property
    def lines(self) -> tuple[str, ...]:
        return self._lines

    def capture(self) -> None:
        """Tidak pernah melempar: shutdown tetap berjalan walau journal/outbox bermasalah."""
        try:
            positions = tuple(self._positions())
        except Exception:
            _log.exception("open positions could not be read on shutdown")
            self._lines = ("Stopped. Open positions could not be read; check `taos status`.",)
            return
        self._lines = shutdown_lines(positions)
        text = notice_text(positions)
        if text is None or self._notify is None:
            return
        try:
            self._notify(text)
        except Exception:
            _log.exception("shutdown notice could not be queued")


def cancel_entries(oms: Oms) -> int:
    """Batalkan order pembuka aktif (stop proteksi dan order reduce-only dibiarkan).

    Mengembalikan jumlah order pembuka yang aktif sebelum dibatalkan; tidak pernah melempar.
    """
    try:
        with oms.lock:
            pending = [r for r in oms.journal.active_orders(oms.venue.name) if not r.reduce_only]
        if pending and not cancel_open_entries(oms):
            _log.warning("some entry orders could not be cancelled on shutdown")
    except Exception:
        _log.exception("cancelling entry orders on shutdown failed")
        return 0
    return len(pending)
