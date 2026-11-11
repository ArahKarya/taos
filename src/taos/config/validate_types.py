"""Tipe hasil validasi config (dipisah agar modul validasi per venue tidak saling mengimpor)."""

from dataclasses import dataclass


@dataclass(frozen=True)
class ConfigIssue:
    field: str
    reason: str

    def __str__(self) -> str:
        return f"{self.field}: {self.reason}"
