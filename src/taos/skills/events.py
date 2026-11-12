"""Sumber sinyal `event` (B52): klasifikasi feed riset oleh model aux menjadi skema sempit.

Balasan model adalah DATA, bukan perintah: hanya satu objek JSON dengan empat kunci yang dikenal
(`bias`, `confidence`, `expires_in_minutes`, `source_ids`) yang diterima; teks tambahan, kunci
lain (mis. ukuran atau stop), tipe salah, angka float untuk rasio di luar 0..1, sumber yang tidak
pernah diberikan, atau balasan yang terlalu panjang ditolak. Umur event dibatasi kode
(`ttl_minutes` strategi), bukan oleh model.

Event hanya MENGONFIRMASI (B52, diperbarui oleh orkestrator): masuk long butuh semua pemicu
script long DAN event bullish; short butuh pemicu script bearish DAN event bearish. Event tidak
pernah memutuskan sendiri dan tidak pernah memicu atau menahan keluar. Ukuran, stop, dan pemeriksaan
risiko tetap dihitung kode dan Risk Engine. Event yang kedaluwarsa, lemah, netral, atau sumber yang
nonaktif tidak pernah mengonfirmasi.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from taos.skills.library import SignalOutcome, inactive_event
from taos.skills.schema import EventSignal, Side

Bias = Literal["bullish", "bearish", "neutral"]
MAX_REPLY_CHARS = 2000
MAX_SOURCE_IDS = 10
SOURCE_ID = r"^s[0-9]{1,2}$"
_FENCE = "```"


class ClassificationError(ValueError):
    """Balasan model tidak memenuhi skema event; diperlakukan sebagai tidak ada event."""


class _Reply(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    bias: Bias
    confidence: Annotated[Decimal, Field(ge=0, le=1)]
    expires_in_minutes: Annotated[int, Field(ge=1, le=1440)]
    source_ids: tuple[Annotated[str, Field(pattern=SOURCE_ID)], ...] = Field(
        max_length=MAX_SOURCE_IDS
    )


@dataclass(frozen=True)
class Classification:
    bias: Bias
    confidence: Decimal
    expires_at: datetime
    source_ids: tuple[str, ...]


@dataclass(frozen=True)
class EventView:
    """Event tersimpan yang dibaca runner."""

    event_id: str
    bias: Bias
    confidence: Decimal
    classified_at: datetime
    expires_at: datetime
    source_ids: tuple[str, ...]


@dataclass(frozen=True)
class EventRequest:
    strategy: str
    strategy_id: str
    symbol: str
    spec: EventSignal
    now: datetime


class EventProvider(Protocol):
    """Event yang berlaku untuk strategi + simbol, atau alasan sumbernya nonaktif."""

    def current(self, request: EventRequest) -> EventView | str: ...


def spec_fingerprint(spec: EventSignal) -> str:
    """Sidik jari bagian spesifikasi yang menentukan isi klasifikasi (M3): sumber, topik, peran,
    dan umur maksimum. Mengubah salah satunya membuat event lama tidak dipakai lagi."""
    data = {
        "sources": [[s.channel, s.url] for s in spec.sources],
        "topic": spec.topic,
        "role": spec.role,
        "ttl_minutes": spec.ttl_minutes,
    }
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def parse_classification(
    text: str, *, known_ids: frozenset[str], now: datetime, ttl_minutes: int
) -> Classification:
    if len(text) > MAX_REPLY_CHARS:
        raise ClassificationError(f"reply too long (> {MAX_REPLY_CHARS} characters)")
    body = _unfence(text.strip())
    if not (body.startswith("{") and body.endswith("}")):
        raise ClassificationError("reply must be exactly one JSON object")
    data = _normalise(_load(body))
    try:
        reply = _Reply.model_validate(data)
    except ValidationError as exc:
        fields = ", ".join(".".join(str(p) for p in e["loc"]) for e in exc.errors())
        raise ClassificationError(f"reply does not match the schema: {fields}") from None
    unknown = sorted(set(reply.source_ids) - known_ids)
    if unknown:
        raise ClassificationError(f"unknown source ids: {', '.join(unknown)}")
    if reply.bias != "neutral" and not reply.source_ids:
        raise ClassificationError("a directional bias must cite at least one source")
    minutes = min(reply.expires_in_minutes, ttl_minutes)
    return Classification(
        reply.bias, reply.confidence, now + timedelta(minutes=minutes), reply.source_ids
    )


def _unfence(text: str) -> str:
    """Satu blok kode ```json ... ``` diterima; isi di luar blok tidak."""
    if not text.startswith(_FENCE):
        return text
    inner = text[len(_FENCE) :]
    if not inner.endswith(_FENCE):
        return text
    inner = inner[: -len(_FENCE)]
    return inner.removeprefix("json").strip()


def _load(body: str) -> dict[str, object]:
    try:
        data: object = json.loads(
            body,
            parse_float=Decimal,
            parse_constant=_reject_constant,
            object_pairs_hook=_no_duplicates,
        )
    except ClassificationError:
        raise
    except ValueError:
        raise ClassificationError("reply is not valid JSON") from None
    if not isinstance(data, dict):
        raise ClassificationError("reply must be a JSON object")
    return data  # pyright: ignore[reportUnknownVariableType]


def _reject_constant(name: str) -> object:
    raise ClassificationError(f"reply is not valid JSON ({name} is not a number)")


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ClassificationError("reply has a duplicate key")
    return dict(pairs)


def _normalise(data: dict[str, object]) -> dict[str, object]:
    """Salinan siap validasi ketat: `confidence` harus angka JSON (bukan teks/boolean), daftar
    JSON menjadi tuple. Tipe lain dibiarkan agar ditolak skema."""
    value = data.get("confidence")
    if isinstance(value, bool) or not isinstance(value, (Decimal, int)):
        raise ClassificationError("reply does not match the schema: confidence")
    ids = data.get("source_ids")
    return {
        **data,
        "confidence": Decimal(value),
        "source_ids": tuple(ids) if isinstance(ids, list) else ids,  # pyright: ignore[reportUnknownArgumentType]
    }


def event_outcome(spec: EventSignal, view: EventView | str, now: datetime) -> SignalOutcome:
    """Terjemahkan event menjadi filter/pemicu. Apa pun selain event segar, cukup yakin, dan
    berarah = sumber nonaktif (tidak ada sisi yang boleh dibuka)."""
    if isinstance(view, str):
        return inactive_event(spec, view)
    problem = _stale_or_weak(spec, view, now)
    if problem is not None:
        return inactive_event(spec, problem)
    side: Side = "long" if view.bias == "bullish" else "short"
    rationale = (
        f"event {view.bias} {_fmt(view.confidence)} until {view.expires_at.isoformat()}"
        f" ({', '.join(view.source_ids)})"
    )
    # Konfirmasi saja (B52, diperbarui): tidak pernah memberi arah, jadi tidak bisa membuka
    # posisi sendiri dan tidak bisa memicu keluar.
    return SignalOutcome(None, rationale, frozenset({side}), filter=True)


def _stale_or_weak(spec: EventSignal, view: EventView, now: datetime) -> str | None:
    if view.expires_at <= now:
        return f"event expired at {view.expires_at.isoformat()}"
    if view.classified_at > now:
        return "event classified in the future (clock skew)"
    if view.confidence < spec.min_confidence:
        return f"confidence {_fmt(view.confidence)} below {_fmt(spec.min_confidence)}"
    if view.bias == "neutral":
        return "event is neutral"
    return None


def _fmt(value: Decimal) -> str:
    return format(value.normalize(), "f")
