"""Tipe papan pipeline (immutable)."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import Literal

TaskStatus = Literal["pending", "ready", "claimed", "done", "failed", "cancelled", "blocked"]
RunStatus = Literal["running", "done", "failed", "cancelled"]
TERMINAL: frozenset[str] = frozenset({"done", "failed", "cancelled", "blocked"})
OPEN: frozenset[str] = frozenset({"pending", "ready", "claimed"})
DEFAULT_MAX_ATTEMPTS = 3
# Label wajib setiap keluaran sintesis (B49). Di sini (bukan di `synthesis`) agar pembaca hanya-baca
# seperti dashboard bisa memakainya tanpa memuat modul LLM.
PROPOSAL_LABEL = "usulan, bukan order"


def _frozen(value: Mapping[str, object]) -> Mapping[str, object]:
    return MappingProxyType(dict(value))


@dataclass(frozen=True)
class TaskSpec:
    """Satu tugas yang akan dimasukkan ke papan; `after` = kunci dependensi di run yang sama."""

    key: str
    kind: str
    payload: Mapping[str, object] = field(default_factory=dict[str, object])
    after: tuple[str, ...] = ()
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    tolerate_failed: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "payload", _frozen(self.payload))
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")


@dataclass(frozen=True)
class DepResult:
    key: str
    kind: str
    status: str
    result: Mapping[str, object]


@dataclass(frozen=True)
class Claim:
    """Tugas yang sedang dipegang satu pekerja; `token` membuktikan kepemilikan lease."""

    task_id: str
    run_id: str
    run_name: str
    key: str
    kind: str
    payload: Mapping[str, object]
    token: str
    attempt: int
    deps: tuple[DepResult, ...] = ()


@dataclass(frozen=True)
class TaskRow:
    id: str
    run_id: str
    key: str
    kind: str
    status: str
    attempts: int
    max_attempts: int
    after: tuple[str, ...]
    error: str
    result: Mapping[str, object]
    claimed_by: str | None
    lease_until: datetime | None
    not_before: datetime | None
    updated_at: datetime


@dataclass(frozen=True)
class RunRow:
    id: str
    name: str
    trigger: str
    status: str
    created_at: datetime
    finished_at: datetime | None
    counts: Mapping[str, int] = field(default_factory=dict[str, int])
