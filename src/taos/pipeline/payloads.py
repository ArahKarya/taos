"""Payload per jenis tugas bawaan, divalidasi saat template dimuat dan saat tugas dijalankan."""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from taos.agents.roles import RESEARCH_TOPICS, ROLES
from taos.marketdata.source import TIMEFRAMES

MARKET_SCAN = "market_scan"
ANALYST_BRIEF = "analyst_brief"
SYNTHESIS = "synthesis"
Kind = Literal["market_scan", "analyst_brief", "synthesis"]
KINDS: tuple[str, ...] = (MARKET_SCAN, ANALYST_BRIEF, SYNTHESIS)
_STRICT = ConfigDict(frozen=True, extra="forbid")


class PayloadError(ValueError):
    """Payload tugas tidak valid untuk jenisnya."""


class ScanPayload(BaseModel):
    """Pindai deterministik (tanpa LLM): perubahan harga + RSI atas allowlist."""

    model_config = _STRICT

    timeframe: str = "1h"
    lookback: int = Field(default=24, ge=2, le=200)
    top: int = Field(default=3, ge=1, le=10)
    symbols: tuple[str, ...] = Field(default=(), max_length=30)

    @model_validator(mode="after")
    def _timeframe(self) -> Self:
        if self.timeframe not in TIMEFRAMES:
            raise ValueError(f"timeframe must be one of {', '.join(sorted(TIMEFRAMES))}")
        return self


class BriefPayload(BaseModel):
    """Satu analis sub-agent: simbol tetap, atau peringkat ke-`pick` dari hasil scan."""

    model_config = _STRICT

    role: str
    symbol: str | None = None
    pick: int | None = Field(default=None, ge=1, le=10)
    topic: str = ""
    question: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def _target(self) -> Self:
        if self.role not in ROLES:
            raise ValueError(f"role must be one of {', '.join(ROLES)}")
        if (self.symbol is None) == (self.pick is None):
            raise ValueError("give exactly one of symbol or pick")
        if not ROLES[self.role].receives_context and self.topic not in RESEARCH_TOPICS:
            raise ValueError(f"research roles need topic: one of {', '.join(RESEARCH_TOPICS)}")
        return self


class SynthesisPayload(BaseModel):
    """Ringkasan LLM atas hasil dependensi: menghasilkan USULAN teks, tidak pernah order."""

    model_config = _STRICT

    focus: str = Field(default="", max_length=200)


_MODELS: dict[str, type[BaseModel]] = {
    MARKET_SCAN: ScanPayload,
    ANALYST_BRIEF: BriefPayload,
    SYNTHESIS: SynthesisPayload,
}


def validate_payload(kind: str, payload: object) -> BaseModel:
    model = _MODELS.get(kind)
    if model is None:
        raise PayloadError(f"unknown task kind {kind!r}; use one of {', '.join(KINDS)}")
    return parse_payload(model, kind, payload)


def parse_payload[T: BaseModel](model: type[T], kind: str, payload: object) -> T:
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        details = "; ".join(f"{'.'.join(map(str, e['loc'])) or kind}: {e['msg']}"
                            for e in exc.errors())  # fmt: skip
        raise PayloadError(f"{kind} payload invalid: {details}") from None
