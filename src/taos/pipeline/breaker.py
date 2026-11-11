"""Pemutus sirkuit per jenis tugas (P15): logika murni, disimpan oleh papan.

closed  -> N kegagalan beruntun dalam jendela -> open (tidak ada klaim baru) selama cooldown.
open    -> cooldown lewat -> half_open: tepat satu tugas percobaan (`probe`) boleh diklaim.
half_open -> percobaan sukses -> closed; gagal -> open lagi (cooldown baru).

Hanya tugas percobaan yang bisa menutup atau melepas pemutus yang tidak closed: tugas lama yang
diklaim sebelum pemutus terbuka tidak boleh menutupnya diam-diam (review F8, LOW). Penundaan
(budget habis) dan kegagalan permanen (payload salah) tidak dihitung sebagai kegagalan.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal

BreakerStatus = Literal["closed", "open", "half_open"]


@dataclass(frozen=True)
class BreakerPolicy:
    failures: int = 3
    window: timedelta = timedelta(minutes=15)
    cooldown: timedelta = timedelta(minutes=10)

    def __post_init__(self) -> None:
        if self.failures < 1:
            raise ValueError("breaker needs at least 1 failure to open")


@dataclass(frozen=True)
class BreakerState:
    kind: str
    state: BreakerStatus = "closed"
    failures: int = 0
    window_start: datetime | None = None
    opened_until: datetime | None = None
    probe: str | None = None  # ID tugas percobaan half-open yang sedang berjalan


def allows(state: BreakerState, now: datetime) -> bool:
    """Apakah klaim baru untuk jenis ini mungkin sekarang (tanpa mengubah state)."""
    if state.state == "closed":
        return True
    if state.state == "open":
        return state.opened_until is None or now >= state.opened_until
    return state.probe is None


def admit(state: BreakerState, now: datetime, task_id: str) -> tuple[bool, BreakerState]:
    """(boleh klaim?, state baru). Open yang cooldown-nya lewat menjadi half_open + probe."""
    if not allows(state, now):
        return False, state
    if state.state == "closed":
        return True, state
    return True, replace(state, state="half_open", probe=task_id)


def on_success(state: BreakerState, task_id: str) -> BreakerState:
    if state.state == "closed":
        return BreakerState(state.kind)
    return BreakerState(state.kind) if state.probe == task_id else state


def on_failure(
    state: BreakerState, now: datetime, policy: BreakerPolicy, task_id: str
) -> BreakerState:
    if state.state == "half_open" and state.probe == task_id:
        return _open(state, now, policy)
    if state.state != "closed":
        return state  # sudah terbuka (atau percobaan lain berjalan): tidak memperpanjang
    fresh = state.window_start is None or now - state.window_start > policy.window
    failures = 1 if fresh else state.failures + 1
    start = now if fresh else state.window_start
    counted = replace(state, failures=failures, window_start=start)
    return _open(counted, now, policy) if failures >= policy.failures else counted


def on_release(state: BreakerState, task_id: str) -> BreakerState:
    """Percobaan milik `task_id` ditunda/dibatalkan (bukan gagal): percobaan berikutnya boleh."""
    if state.state == "half_open" and state.probe == task_id:
        return replace(state, probe=None)
    return state


def _open(state: BreakerState, now: datetime, policy: BreakerPolicy) -> BreakerState:
    return replace(state, state="open", opened_until=now + policy.cooldown, probe=None)
