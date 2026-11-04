"""State machine order (FR-OMS-01). Transisi di luar tabel ini adalah bug dan ditolak."""

from collections.abc import Mapping
from types import MappingProxyType

from taos.domain.types import OrderStatus

TRANSITIONS: Mapping[OrderStatus, frozenset[OrderStatus]] = MappingProxyType(
    {
        "PROPOSED": frozenset({"APPROVED", "REJECTED"}),
        "APPROVED": frozenset({"SUBMITTING"}),
        "SUBMITTING": frozenset({"SUBMITTED", "VENUE_REJECTED", "EXPIRED"}),
        "SUBMITTED": frozenset({"PARTIALLY_FILLED", "FILLED", "CANCELLED", "EXPIRED"}),
        "PARTIALLY_FILLED": frozenset({"PARTIALLY_FILLED", "FILLED", "CANCELLED", "EXPIRED"}),
        "REJECTED": frozenset(),
        "FILLED": frozenset(),
        "CANCELLED": frozenset(),
        "EXPIRED": frozenset(),
        "VENUE_REJECTED": frozenset(),
    }
)
ACTIVE: frozenset[OrderStatus] = frozenset(
    {"APPROVED", "SUBMITTING", "SUBMITTED", "PARTIALLY_FILLED"}
)
TERMINAL: frozenset[OrderStatus] = frozenset(s for s, nxt in TRANSITIONS.items() if not nxt)


class IllegalTransitionError(RuntimeError):
    pass


def check_transition(current: OrderStatus, target: OrderStatus) -> None:
    if target not in TRANSITIONS[current]:
        raise IllegalTransitionError(f"order cannot move from {current} to {target}")


def path_to(current: OrderStatus, target: OrderStatus) -> tuple[OrderStatus, ...]:
    """Urutan transisi legal dari `current` ke `target` (mis. SUBMITTING -> SUBMITTED -> FILLED).

    Venue bisa langsung melaporkan status akhir; OMS tetap mencatat setiap langkah.
    """
    if target == current and current in TRANSITIONS[current]:
        return (target,)
    if target in TRANSITIONS[current]:
        return (target,)
    for middle in sorted(TRANSITIONS[current]):
        if target in TRANSITIONS[middle]:
            return (middle, target)
    raise IllegalTransitionError(f"no legal path from {current} to {target}")
