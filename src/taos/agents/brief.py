"""`AnalystBrief` (PRD 11.1): output terstruktur child sub-agent, divalidasi ketat."""

import json
import re
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

Domain = Literal["macro_news", "whale_onchain", "technical_scanner", "sentiment"]
Flag = Annotated[str, StringConstraints(min_length=1, max_length=120)]
_OBJECT = re.compile(r"\{.*\}", re.DOTALL)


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
    """Objek JSON pertama di jawaban child; angka sebagai Decimal (tanpa float, aturan #3)."""
    match = _OBJECT.search(text)
    if match is None:
        raise BriefError("child did not return a JSON object")
    try:
        data = json.loads(match.group(0), parse_float=Decimal, parse_int=Decimal)
        brief = AnalystBrief.model_validate(data)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise BriefError(f"child returned an invalid AnalystBrief: {str(exc)[:300]}") from None
    if brief.domain != domain:
        raise BriefError(f"child answered as {brief.domain}, expected {domain}")
    return brief
