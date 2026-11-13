"""Keluaran LLM autopilot (A1 §2.3): JSON ketat. Apa pun yang cacat = TIDAK ADA aksi.

Bentuk luar diperiksa di sini (objek dengan tepat `actions` dan `summary`, maks. 3 aksi, tiap aksi
objek ber-`action` teks). Isi tiap aksi (nama di katalog, parameter, batas) diperiksa validator
per aksi: aksi yang gagal ditolak dan dicatat, aksi lain tetap dinilai. Angka pecahan dibaca
sebagai `Decimal` (tidak pernah float); NaN/Infinity dan kunci ganda ditolak. Angka di luar
batas (> 18 digit signifikan atau |eksponen| > 6) menjadi `Oversized`: bukan angka bagi
validator (aksinya ditolak), dan tidak pernah sampai ke aritmetika `Decimal` raksasa.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from types import MappingProxyType
from typing import cast

MAX_ACTIONS = 3
MAX_SUMMARY = 600
MAX_OUTPUT = 16_384
MAX_DIGITS = 18
MAX_EXPONENT = 6
_FENCE = re.compile(r"^```(?:json)?\s*\n(.*)\n```$", re.DOTALL)

# Skema yang dikirim ke model dan dipegang kode (validator = sumber kebenaran, bukan model).
DECISION_SCHEMA: Mapping[str, object] = MappingProxyType({
    "type": "object",
    "additionalProperties": False,
    "required": ["actions", "summary"],
    "properties": {
        "summary": {"type": "string", "maxLength": MAX_SUMMARY},
        "actions": {"type": "array", "maxItems": MAX_ACTIONS, "items": {"oneOf": [
            {"required": ["action", "strategy", "reason"],
             "properties": {"action": {"const": "activate"}, "strategy": {"type": "string"},
                            "reason": {"type": "string"}}},
            {"required": ["action", "strategy", "reason"],
             "properties": {"action": {"const": "pause"}, "strategy": {"type": "string"},
                            "reason": {"type": "string"}}},
            {"required": ["action", "strategy", "params", "reason"],
             "properties": {"action": {"const": "tune"}, "strategy": {"type": "string"},
                            "params": {"type": "object", "maxProperties": 4,
                                       "additionalProperties": {"type": "number"}},
                            "reason": {"type": "string"}}},
            {"required": ["action", "strategy", "mode", "days", "reason"],
             "properties": {"action": {"const": "backtest"}, "strategy": {"type": "string"},
                            "mode": {"enum": ["run", "walkforward"]},
                            "days": {"type": "integer", "minimum": 30, "maximum": 365},
                            "grid": {"type": "array", "maxItems": 4,
                                     "items": {"type": "string"}},
                            "reason": {"type": "string"}}},
            {"required": ["action", "reason"],
             "properties": {"action": {"const": "hold"}, "reason": {"type": "string"}}},
        ]}},
    },
})  # fmt: skip


class DecisionError(ValueError):
    """Keluaran model tidak sesuai bentuk: siklus ini tanpa aksi."""


@dataclass(frozen=True)
class Proposal:
    action: str
    fields: Mapping[str, object] = field(default_factory=dict[str, object])

    def __post_init__(self) -> None:
        object.__setattr__(self, "fields", MappingProxyType(dict(self.fields)))

    def get(self, key: str) -> object:
        return self.fields.get(key)


@dataclass(frozen=True)
class Decision:
    proposals: tuple[Proposal, ...]
    summary: str


def _pairs(items: list[tuple[str, object]]) -> dict[str, object]:
    found: dict[str, object] = {}
    for key, value in items:
        if key in found:
            raise DecisionError(f"duplicate key {key!r}")
        found[key] = value
    return found


def _constant(name: str) -> object:
    raise DecisionError(f"{name} is not a number")


@dataclass(frozen=True)
class Oversized:
    """Angka JSON di luar batas; disimpan sebagai teks pendek, tidak pernah dihitung."""

    text: str

    def __str__(self) -> str:
        return f"oversized number {self.text[:24]}"


def _bounded(value: Decimal, text: str) -> Decimal | Oversized:
    sign, digits, exponent = value.as_tuple()
    del sign
    adjusted = value.adjusted() if value else 0
    if not isinstance(exponent, int) or len(digits) > MAX_DIGITS or abs(adjusted) > MAX_EXPONENT:
        return Oversized(text[:40])
    return value


def _float(text: str) -> Decimal | Oversized:
    if len(text) > MAX_DIGITS + 12:
        return Oversized(text[:40])
    return _bounded(Decimal(text), text)


def _int(text: str) -> int | Oversized:
    if len(text.lstrip("-")) > MAX_DIGITS:
        return Oversized(text[:40])
    return int(text)


def _load(text: str) -> object:
    if len(text) > MAX_OUTPUT:
        raise DecisionError("output too large")
    body = text.strip()
    fenced = _FENCE.match(body)
    if fenced is not None:
        body = fenced.group(1).strip()
    try:
        return json.loads(body, parse_float=_float, parse_int=_int, parse_constant=_constant,
                          object_pairs_hook=_pairs)  # fmt: skip
    except ValueError as exc:
        if isinstance(exc, DecisionError):
            raise
        raise DecisionError(f"not JSON: {str(exc)[:120]}") from None


def parse_decision(text: str) -> Decision:
    data = _load(text)
    if not isinstance(data, dict):
        raise DecisionError("top level must be an object")
    top = cast("dict[str, object]", data)
    if set(top) != {"actions", "summary"}:
        raise DecisionError("top level must have exactly actions and summary")
    summary, actions = top["summary"], top["actions"]
    if not isinstance(summary, str) or len(summary) > MAX_SUMMARY:
        raise DecisionError(f"summary must be text of at most {MAX_SUMMARY} characters")
    if not isinstance(actions, list):
        raise DecisionError("actions must be a list")
    items = cast("list[object]", actions)
    if len(items) > MAX_ACTIONS:
        raise DecisionError(f"at most {MAX_ACTIONS} actions per cycle")
    return Decision(tuple(_proposal(item) for item in items), summary)


def _proposal(item: object) -> Proposal:
    if not isinstance(item, dict):
        raise DecisionError("each action must be an object")
    fields = cast("dict[str, object]", item)
    name = fields.get("action")
    if not isinstance(name, str) or not name:
        raise DecisionError("each action needs an action name")
    return Proposal(name[:32], {k: v for k, v in fields.items() if k != "action"})
