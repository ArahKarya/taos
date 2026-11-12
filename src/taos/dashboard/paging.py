"""Paginasi keyset API v1: `limit` 1..200 dan cursor buram (base64url JSON, terikat endpoint).

Cursor memuat kunci urut baris terakhir halaman (mis. `[created_at, rowid]`), bukan offset:
baris baru tidak menggeser halaman lama, dan query tetap memakai indeks (`WHERE (k) < (?)`).
"""

import base64
import binascii
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import cast

from taos.dashboard.apijson import ApiError

_DIGITS = re.compile(r"[0-9]{1,4}")  # ASCII saja: `isdigit()` menerima '²' dan angka non-Latin
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
_MAX_CURSOR = 512

type Key = Sequence[str | int]


def parse_limit(raw: str | None, *, default: int = DEFAULT_LIMIT, maximum: int = MAX_LIMIT) -> int:
    if raw is None:
        return default
    if not _DIGITS.fullmatch(raw) or not 1 <= int(raw) <= maximum:
        raise ApiError(400, "bad_request", f"limit must be an integer 1..{maximum}")
    return int(raw)


def encode_cursor(scope: str, key: Key) -> str:
    raw = json.dumps([scope, list(key)], separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _bad() -> ApiError:
    return ApiError(400, "bad_cursor", "cursor is not valid for this request")


def _fits(parts: list[object], shape: str | None) -> bool:
    """`shape` = satu huruf per bagian kunci: `s` string, `i` bilangan bulat (bukan bool)."""
    if shape is None:
        return True
    if len(parts) != len(shape):
        return False
    for part, kind in zip(parts, shape, strict=True):
        if kind == "s" and not isinstance(part, str):
            return False
        if kind == "i" and (isinstance(part, bool) or not isinstance(part, int)):
            return False
    return True


def decode_cursor(scope: str, cursor: str, *, shape: str | None = None) -> list[str | int]:
    if len(cursor) > _MAX_CURSOR:
        raise _bad()
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        value = json.loads(raw.decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise _bad() from None
    if not isinstance(value, list) or len(cast("list[object]", value)) != 2:
        raise _bad()
    found_scope, key = cast("list[object]", value)
    if found_scope != scope or not isinstance(key, list):
        raise _bad()
    parts = cast("list[object]", key)
    if not parts or not all(isinstance(p, str | int) and not isinstance(p, bool) for p in parts):
        raise _bad()
    if not _fits(parts, shape):
        raise _bad()
    return cast("list[str | int]", parts)


@dataclass(frozen=True)
class Page[T]:
    """`rows` diambil `limit + 1`: baris ekstra hanya menandai ada halaman berikutnya."""

    items: tuple[T, ...]
    limit: int
    next_cursor: str | None

    def meta(self) -> dict[str, object]:
        return {"limit": self.limit, "next_cursor": self.next_cursor}


def paginate[T](scope: str, rows: Sequence[T], *, limit: int, key: Callable[[T], Key]) -> Page[T]:
    """Fungsi (bukan classmethod) agar tipe baris tersimpulkan dari `rows`."""
    items = tuple(rows[:limit])
    more = len(rows) > limit and bool(items)
    return Page(items, limit, encode_cursor(scope, key(items[-1])) if more else None)
