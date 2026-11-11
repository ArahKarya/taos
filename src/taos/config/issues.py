"""Satu pelanggaran validasi kombinasi config (FR-CFG-05)."""

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class ConfigIssue:
    field: str
    reason: str

    def __str__(self) -> str:
        return f"{self.field}: {self.reason}"


def plain(value: Decimal) -> str:
    return format(value.normalize(), "f")
