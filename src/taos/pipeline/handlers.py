"""Kontrak handler tugas dan registry yang menolak toolset terlarang (B49).

Pekerja papan hanya menghasilkan analisis/usulan. Handler mendeklarasikan toolset yang ia
butuhkan; registry menolak handler yang meminta toolset di `FORBIDDEN_TOOLSETS` (trade, memori,
delegasi, skill, akun, journal) — aturan yang sama dengan child sub-agent (B31).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol

from taos.agents.roles import FORBIDDEN_TOOLSETS
from taos.pipeline.model import Claim

DEFAULT_WAIT = timedelta(minutes=10)


class TaskDeferred(Exception):  # noqa: N818 - sinyal kendali, bukan kesalahan
    """Belum bisa dikerjakan sekarang (budget LLM habis, slot penuh): tunggu, bukan gagal."""

    def __init__(self, reason: str, wait: timedelta = DEFAULT_WAIT) -> None:
        super().__init__(reason)
        self.wait = wait


class TaskFailed(Exception):  # noqa: N818 - hasil tugas, bukan bug
    """Tugas gagal; `permanent` = jangan dicoba ulang (payload salah, input tidak ada)."""

    def __init__(self, reason: str, *, permanent: bool = False) -> None:
        super().__init__(reason)
        self.permanent = permanent


class HandlerError(ValueError):
    """Handler tidak boleh didaftarkan."""


class Handler(Protocol):
    @property
    def kind(self) -> str: ...

    @property
    def uses_llm(self) -> bool: ...

    @property
    def toolsets(self) -> tuple[str, ...]: ...

    def run(self, claim: Claim) -> Mapping[str, object]: ...


@dataclass(frozen=True)
class Handlers:
    """Registry immutable: jenis tugas -> handler."""

    by_kind: Mapping[str, Handler]

    @classmethod
    def of(cls, *handlers: Handler) -> "Handlers":
        found: dict[str, Handler] = {}
        for handler in handlers:
            forbidden = sorted(set(handler.toolsets) & FORBIDDEN_TOOLSETS)
            if forbidden:
                raise HandlerError(
                    f"board handler {handler.kind} may not use toolset(s) {', '.join(forbidden)}"
                )
            if handler.kind in found:
                raise HandlerError(f"duplicate board handler for {handler.kind}")
            found[handler.kind] = handler
        return cls(found)

    @property
    def kinds(self) -> frozenset[str]:
        return frozenset(self.by_kind)

    def llm_kinds(self) -> frozenset[str]:
        return frozenset(k for k, h in self.by_kind.items() if h.uses_llm)
