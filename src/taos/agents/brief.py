"""`AnalystBrief` (PRD 11.1): output terstruktur child sub-agent, divalidasi ketat."""

import json
import re
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from taos.memory.store import plain_text

Domain = Literal["macro_news", "whale_onchain", "technical_scanner", "sentiment"]
Flag = Annotated[str, StringConstraints(min_length=1, max_length=120)]
_LINK = re.compile(r"(https?://|www\.)\S+", re.IGNORECASE)


class BriefError(ValueError):
    """Output child tidak valid: dihitung sebagai kegagalan child (FR-SUB-04)."""


class AnalystBrief(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    domain: Domain
    bias: Literal["bullish", "bearish", "neutral"]
    score: Decimal = Field(ge=-1, le=1)  # -1.0 s/d +1.0
    confidence: Decimal = Field(ge=0, le=1)
    one_line_summary: str = Field(min_length=1, max_length=160)
    red_flags: tuple[Flag, ...] = Field(default=(), max_length=5)


def parse_brief(text: str, domain: Domain) -> AnalystBrief:
    """Objek JSON pertama di jawaban child; angka sebagai Decimal (tanpa float, aturan #3).

    Teks brief berasal dari child yang membaca sumber luar: karakter tak terlihat dan tautan
    dibuang sebelum sampai ke parent (review #99, M4).
    """
    start = text.find("{")
    if start < 0:
        raise BriefError("child did not return a JSON object")
    try:
        data, _end = json.JSONDecoder(parse_float=Decimal, parse_int=Decimal).raw_decode(
            text[start:]
        )
        brief = AnalystBrief.model_validate(data)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise BriefError(f"child returned an invalid AnalystBrief: {str(exc)[:300]}") from None
    if brief.domain != domain:
        raise BriefError(f"child answered as {brief.domain}, expected {domain}")
    return brief.model_copy(
        update={
            "one_line_summary": _clean(brief.one_line_summary),
            "red_flags": tuple(_clean(flag) for flag in brief.red_flags),
        }
    )


def _clean(text: str) -> str:
    return _LINK.sub("[link removed]", plain_text(text))
