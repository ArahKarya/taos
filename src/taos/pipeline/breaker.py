"""Pemutus sirkuit per jenis tugas (P15): logika murni, disimpan oleh papan.

closed  -> N kegagalan beruntun dalam jendela -> open (tidak ada klaim baru) selama cooldown.
open    -> cooldown lewat -> half_open: tepat satu tugas percobaan boleh diklaim.
half_open -> percobaan sukses -> closed; gagal -> open lagi (cooldown baru).
Penundaan (budget habis) bukan kegagalan dan tidak memengaruhi pemutus.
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
    probing: bool = False


def admit(state: BreakerState, now: datetime) -> tuple[bool, BreakerState]:
    """(boleh klaim?, state baru). Open yang cooldown-nya lewat menjadi half_open + probing."""
    if state.state == "closed":
        return True, state
    if state.state == "open":
        if state.opened_until is not None and now < state.opened_until:
            return False, state
        return True, replace(state, state="half_open", probing=True)
    if state.probing:
        return False, state
    return True, replace(state, probing=True)


def on_success(state: BreakerState) -> BreakerState:
    return BreakerState(state.kind)


def on_failure(state: BreakerState, now: datetime, policy: BreakerPolicy) -> BreakerState:
    if state.state != "closed":
        return _open(state, now, policy)
    fresh = state.window_start is None or now - state.window_start > policy.window
    failures = 1 if fresh else state.failures + 1
    start = now if fresh else state.window_start
    counted = replace(state, failures=failures, window_start=start)
    return _open(counted, now, policy) if failures >= policy.failures else counted


def on_release(state: BreakerState) -> BreakerState:
    """Tugas percobaan ditunda (bukan gagal): percobaan berikutnya boleh diklaim."""
    return replace(state, probing=False) if state.state == "half_open" else state


def _open(state: BreakerState, now: datetime, policy: BreakerPolicy) -> BreakerState:
    return replace(state, state="open", opened_until=now + policy.cooldown, probing=False)
