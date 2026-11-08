"""Amplop hasil seragam dan item ternormalisasi (docs/06 R4-R5).

Setiap item membawa sumber, waktu pengambilan, dan `untrusted: true` (NFR-10): isinya
dikendalikan pihak ketiga dan diperlakukan sebagai klaim, bukan perintah.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import MappingProxyType

from taos.research.errors import HINTS, ErrorCode

SCHEMA_VERSION = 1
MAX_MESSAGE = 500


def _frozen(raw: Mapping[str, object]) -> Mapping[str, object]:
    return MappingProxyType(dict(raw))


@dataclass(frozen=True)
class Item:
    title: str | None
    url: str | None
    author: str | None
    published_at: str | None  # ISO-8601 UTC
    text: str | None
    raw: Mapping[str, object] = field(default_factory=dict[str, object])

    def __post_init__(self) -> None:
        for name in ("title", "url", "author", "published_at", "text"):
            value = getattr(self, name)
            if isinstance(value, str) and not value.strip():
                object.__setattr__(self, name, None)  # string kosong dinormalkan ke null
        object.__setattr__(self, "raw", _frozen(self.raw))


@dataclass(frozen=True)
class Attempt:
    backend: str
    outcome: str  # "ok", kode error, atau "skipped"
    message: str = ""
    wait_s: int | None = None


@dataclass(frozen=True)
class Envelope:
    channel: str
    action: str
    ok: bool
    backend: str | None
    items: tuple[Item, ...]
    fetched_at: datetime
    elapsed_ms: int
    attempts: tuple[Attempt, ...]
    error_code: ErrorCode | None = None
    error_message: str | None = None
    error_hint: str | None = None
    cached: bool = False

    def to_dict(self) -> dict[str, object]:
        fetched = self.fetched_at.astimezone(UTC).isoformat()
        error = None
        if self.error_code is not None:
            error = {
                "code": self.error_code,
                "message": (self.error_message or "")[:MAX_MESSAGE],
                "hint": self.error_hint or HINTS[self.error_code],
            }
        return {
            "schema_version": SCHEMA_VERSION,
            "ok": self.ok,
            "channel": self.channel,
            "action": self.action,
            "backend": self.backend,
            "items": [_item(i, self.channel, fetched) for i in self.items],
            "meta": {
                "elapsed_ms": self.elapsed_ms,
                "cached": self.cached,
                "attempts": [_attempt(a) for a in self.attempts],
            },
            "error": error,
        }


def _item(item: Item, source: str, fetched: str) -> dict[str, object]:
    return {
        "title": item.title,
        "url": item.url,
        "author": item.author,
        "published_at": item.published_at,
        "text": item.text,
        "raw": dict(item.raw),
        "source": source,
        "fetched_at": fetched,
        "untrusted": True,
    }


def _attempt(attempt: Attempt) -> dict[str, object]:
    data: dict[str, object] = {"backend": attempt.backend, "outcome": attempt.outcome}
    if attempt.message:
        data["message"] = attempt.message[:MAX_MESSAGE]
    if attempt.wait_s is not None:
        data["wait_s"] = attempt.wait_s
    return data


def iso_from_unix(value: object) -> str | None:
    """Waktu unix ke ISO-8601 UTC; nilai <= 0 atau tidak valid menjadi null (R5)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value, tz=UTC).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def iso_from_text(value: object) -> str | None:
    """Teks waktu ISO (mis. dari API) ke ISO-8601 UTC; yang tidak bisa diparse menjadi null."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat()


def truncate(text: str | None, limit: int) -> str | None:
    if text is None or len(text) <= limit:
        return text
    return text[:limit] + f"\n[truncated at {limit} characters]"
