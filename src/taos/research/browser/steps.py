"""Langkah sesi browser (B65 §4): ruang aksi kecil yang divalidasi ketat.

Hanya `open` (url), `scroll` (down/up), dan `follow` (nomor dari tabel terakhir). Parameter lain
ditolak, bukan diabaikan (R3): tidak ada jalan untuk mengirim selector, teks, atau skrip.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, cast

from taos.research.browser.snapshot import MAX_LINKS
from taos.research.errors import ResearchError

MAX_STEPS = 6
MAX_URL = 2000
StepAction = Literal["open", "scroll", "follow"]
_KEYS: dict[str, frozenset[str]] = {
    "open": frozenset({"action", "url"}),
    "scroll": frozenset({"action", "direction"}),
    "follow": frozenset({"action", "n"}),
}

STEPS_SCHEMA: dict[str, object] = {
    "type": "array",
    "minItems": 1,
    "maxItems": MAX_STEPS,
    "items": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["open", "scroll", "follow"]},
            "url": {"type": "string", "minLength": 1, "maxLength": MAX_URL},
            "direction": {"type": "string", "enum": ["down", "up"]},
            "n": {"type": "integer", "minimum": 1, "maximum": MAX_LINKS},
        },
        "required": ["action"],
        "additionalProperties": False,
    },
}


@dataclass(frozen=True)
class Step:
    action: StepAction
    url: str | None = None
    direction: Literal["down", "up"] | None = None
    n: int | None = None


def _bad(message: str) -> ResearchError:
    return ResearchError("invalid_input", f"steps: {message}")


def parse_steps(raw: object) -> tuple[Step, ...]:
    if not isinstance(raw, (list, tuple)):
        raise _bad("must be a list of {action, ...} objects")
    rows = cast("list[object] | tuple[object, ...]", raw)
    if not 1 <= len(rows) <= MAX_STEPS:
        raise _bad(f"between 1 and {MAX_STEPS} steps per session")
    return tuple(_step(index, row) for index, row in enumerate(rows, 1))


def _step(index: int, row: object) -> Step:
    if not isinstance(row, Mapping):
        raise _bad(f"step {index} must be an object")
    data = cast("Mapping[str, object]", row)
    action = data.get("action")
    if not isinstance(action, str) or action not in _KEYS:
        raise _bad(f"step {index}: action must be open, scroll, or follow")
    extra = sorted(set(data) - _KEYS[action])
    if extra:
        raise _bad(f"step {index}: unknown field(s) {', '.join(extra)} for {action}")
    if action == "open":
        return Step("open", url=_url(index, data.get("url")))
    if action == "scroll":
        direction = data.get("direction")
        if direction not in ("down", "up"):
            raise _bad(f"step {index}: direction must be down or up")
        return Step("scroll", direction="down" if direction == "down" else "up")
    return Step("follow", n=_index(index, data.get("n")))


def _url(index: int, value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_URL:
        raise _bad(f"step {index}: open needs a url")
    return value.strip()


def _index(index: int, value: object) -> int:
    if isinstance(value, bool):
        raise _bad(f"step {index}: n must be a link number, not a boolean")
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if not isinstance(value, int) or not 1 <= value <= MAX_LINKS:
        raise _bad(f"step {index}: n must be a link number between 1 and {MAX_LINKS}")
    return value
