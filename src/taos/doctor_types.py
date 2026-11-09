"""Tipe hasil `taos doctor` (dipisah agar modul pemeriksaan lain tidak mengimpor doctor)."""

from dataclasses import dataclass
from typing import Literal

Status = Literal["ok", "warn", "fail"]


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: Status
    detail: str
    fix: str | None = None
