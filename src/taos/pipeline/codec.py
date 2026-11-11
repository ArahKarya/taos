"""JSON aman-Decimal dan stempel waktu papan.

Payload dan hasil tugas memuat harga/skor: `Decimal` ditulis sebagai string dan angka pecahan dibaca
kembali sebagai `Decimal`, tidak pernah `float` (aturan #3). Waktu selalu UTC dengan mikrodetik
supaya perbandingan teks di SQL setara dengan perbandingan waktu.
"""

import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import cast


class CodecError(ValueError):
    """Nilai tidak bisa disimpan sebagai JSON papan."""


def _default(value: object) -> object:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, tuple | frozenset | set):
        return list(cast("Iterable[object]", value))
    if isinstance(value, Mapping):
        return dict(cast("Mapping[str, object]", value))
    raise CodecError(f"cannot store {type(value).__name__} on the board")


def dumps(value: Mapping[str, object]) -> str:
    if any(isinstance(v, float) for v in _walk(value)):
        raise CodecError("floats are not allowed on the board; use Decimal or string")
    return json.dumps(value, default=_default, sort_keys=True, ensure_ascii=False)


def loads(text: str | None) -> dict[str, object]:
    if not text:
        return {}
    data: object = json.loads(text, parse_float=Decimal)
    if not isinstance(data, dict):
        raise CodecError("board JSON must be an object")
    return cast("dict[str, object]", data)


def _walk(value: object) -> list[object]:
    """Semua nilai daun (untuk menolak float sebelum disimpan)."""
    found: list[object] = []
    stack: list[object] = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, Mapping):
            stack.extend(cast("Mapping[str, object]", item).values())
        elif isinstance(item, list | tuple):
            stack.extend(cast("Iterable[object]", item))
        else:
            found.append(item)
    return found


def stamp(when: datetime) -> str:
    return when.astimezone(UTC).isoformat(timespec="microseconds")


def parse_stamp(text: object) -> datetime | None:
    return datetime.fromisoformat(str(text)) if text else None
