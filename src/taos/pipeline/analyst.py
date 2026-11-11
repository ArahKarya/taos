"""Handler `analyst_brief`: jalankan `Delegator` yang sudah ada → simpan AnalystBrief.

Child analis memakai role B31 (market atau research saja); papan menolak Delegator yang bisa
merakit toolset terlarang. Konteks child hanya baris pindaian (angka pasar publik), tidak pernah
saldo, posisi, atau order (pelajaran #52).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol, cast

from taos.agents.delegate import DelegationBusy, DelegationError
from taos.agents.roles import FORBIDDEN_TOOLSETS, ROLES
from taos.memory.store import plain_text
from taos.pipeline.codec import dumps
from taos.pipeline.handlers import HandlerError, TaskDeferred, TaskFailed
from taos.pipeline.model import Claim, DepResult
from taos.pipeline.payloads import ANALYST_BRIEF, MARKET_SCAN, BriefPayload, PayloadError
from taos.pipeline.payloads import parse_payload as parse

CONTEXT_MAX = 1500
ERROR_TEXT = 160


class Delegate(Protocol):
    @property
    def toolsets(self) -> frozenset[str]: ...

    def delegate(
        self, role: str, symbol: str, topic: str = "", question: str = "", context: str = ""
    ) -> dict[str, object]: ...


@dataclass(frozen=True)
class AnalystBriefHandler:
    delegator: Delegate
    kind: str = ANALYST_BRIEF
    uses_llm: bool = True

    def __post_init__(self) -> None:
        leaked = sorted(self.delegator.toolsets & FORBIDDEN_TOOLSETS)
        if leaked:
            # Pertahanan berlapis (B49): pekerja papan tidak pernah bisa merakit tool trading.
            raise HandlerError(f"board analysts may not reach toolset(s) {', '.join(leaked)}")

    @property
    def toolsets(self) -> tuple[str, ...]:
        return tuple(sorted({t for role in ROLES.values() for t in role.toolsets}))

    def run(self, claim: Claim) -> Mapping[str, object]:
        try:
            payload = parse(BriefPayload, ANALYST_BRIEF, dict(claim.payload))
        except PayloadError as exc:
            raise TaskFailed(str(exc), permanent=True) from None
        scan = _scan(claim.deps)
        symbol = payload.symbol or _picked(scan, payload.pick or 1)
        if symbol is None:
            return {"skipped": f"scan has no rank {payload.pick}", "role": payload.role}
        try:
            return self.delegator.delegate(
                payload.role, symbol, payload.topic, payload.question, _context(scan, symbol)
            )
        except DelegationBusy as exc:
            raise TaskDeferred(str(exc), timedelta(seconds=exc.wait_s)) from None
        except DelegationError as exc:
            # Pesan bisa memuat potongan keluaran child: hanya teks polos pendek yang disimpan.
            raise TaskFailed(plain_text(str(exc))[:ERROR_TEXT]) from None


def _scan(deps: tuple[DepResult, ...]) -> Mapping[str, object] | None:
    for dep in deps:
        if dep.kind == MARKET_SCAN and dep.status == "done":
            return dep.result
    return None


def _picked(scan: Mapping[str, object] | None, rank: int) -> str | None:
    top = scan.get("top") if scan is not None else None
    if not isinstance(top, list):
        return None
    names = [str(s) for s in cast("list[object]", top)]
    return names[rank - 1] if len(names) >= rank else None


def _context(scan: Mapping[str, object] | None, symbol: str) -> str:
    ranked = scan.get("ranked") if scan is not None else None
    if not isinstance(ranked, list):
        return ""
    for row in cast("list[object]", ranked):
        if isinstance(row, dict):
            fields = cast("dict[str, object]", row)
            if fields.get("symbol") == symbol:
                return f"Deterministic market scan row: {dumps(fields)}"[:CONTEXT_MAX]
    return ""
