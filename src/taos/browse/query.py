"""Pencarian journal hanya-baca dan pemformatan sel (FR-JRN-04).

Format sel adalah kontrak ekspor: Decimal sebagai teks polos (tanpa eksponen, tanpa float), waktu
ISO-8601 UTC, id uuid hex bertanda hubung, dan semua teks lain lewat `taos.obs.logging.redact`
setelah rahasia `.env` profil didaftarkan, sehingga tidak ada nilai rahasia yang keluar.
"""

import re
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from taos.browse.kinds import KINDS, Database, KindSpec
from taos.config.profile import ProfileError, ProfilePaths, profile_paths
from taos.config.secrets import SecretsError, load_secrets
from taos.dashboard.readonly import SchemaNotReadyError, open_readonly, require_current_schema
from taos.journal.decimal_codec import from_db, to_db
from taos.obs.logging import redact

DEFAULT_LIMIT = 50
MAX_LIMIT = 10_000
# Daemon menulis dalam transaksi pendek; pembaca WAL tidak diblokir, timeout hanya untuk
# checkpoint/recovery yang sesekali mengunci.
BUSY_TIMEOUT_S = 5
_HEX_ID = re.compile(r"[0-9a-f]{32}")


class BrowseError(Exception):
    """Pencarian/ekspor tidak bisa dijalankan; pesannya aman ditampilkan ke operator."""


@dataclass(frozen=True)
class JournalQuery:
    profile: str
    kind: str
    symbol: str | None = None
    strategy: str | None = None
    since: datetime | None = None
    until: datetime | None = None  # eksklusif
    text: str | None = None
    limit: int | None = DEFAULT_LIMIT  # None: semua baris (ekspor)


@dataclass(frozen=True)
class SearchResult:
    kind: str
    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


@contextmanager
def open_journal(path: Path, database: Database) -> Generator[sqlite3.Connection]:
    try:
        conn = open_readonly(path, timeout_s=BUSY_TIMEOUT_S)
    except FileNotFoundError:
        raise BrowseError(f"{path.name} does not exist yet; start taos run once") from None
    try:
        require_current_schema(conn, database)
        yield conn
    except SchemaNotReadyError as exc:
        raise BrowseError(str(exc)) from None
    finally:
        conn.close()


def search(query: JournalQuery) -> SearchResult:
    spec = _spec(query)
    paths = _paths(query.profile)
    _register_profile_secrets(paths)
    sql, params = _sql(spec, query)
    path = paths.trades_db if spec.database == "trades" else paths.state_db
    try:
        with open_journal(path, spec.database) as conn:
            raw = conn.execute(sql, params).fetchall()
    except sqlite3.Error as exc:
        raise BrowseError(f"cannot read {path.name}: {exc}") from None
    rows = tuple(tuple(_cell(spec, col, v) for col, v in zip(spec.columns, row, strict=True))
                 for row in raw)  # fmt: skip
    return SearchResult(query.kind, spec.columns, rows)


def _spec(query: JournalQuery) -> KindSpec:
    spec = KINDS.get(query.kind)
    if spec is None:
        raise BrowseError(f"unknown kind {query.kind!r}; expected one of {', '.join(KINDS)}")
    if query.symbol is not None and spec.symbol is None:
        raise BrowseError(f"kind {query.kind} has no symbol; drop --symbol")
    if query.strategy is not None and spec.strategy is None:
        raise BrowseError(f"kind {query.kind} has no strategy; drop --strategy")
    if query.text is not None and spec.text is None:
        raise BrowseError(f"kind {query.kind} has no text to search; drop --text")
    if query.limit is not None and not 1 <= query.limit <= MAX_LIMIT:
        raise BrowseError(f"--limit must be between 1 and {MAX_LIMIT}")
    return spec


def _paths(profile: str) -> ProfilePaths:
    try:
        paths = profile_paths(profile)
    except ProfileError as exc:
        raise BrowseError(str(exc)) from None
    if not paths.config.exists():
        raise BrowseError(f"profile '{profile}' not found")
    return paths


def _register_profile_secrets(paths: ProfilePaths) -> None:
    """Nilai `.env` didaftarkan ke redaksi; `.env` yang tidak aman = gagal tertutup."""
    if not paths.env.exists():
        return
    try:
        load_secrets(paths.env)
    except SecretsError as exc:
        raise BrowseError(f"refusing to read the journal: {exc}") from None


def _sql(spec: KindSpec, query: JournalQuery) -> tuple[str, list[object]]:
    where: list[str] = []
    params: list[object] = []
    for expr, value in (
        (f"{spec.time} >= ?", _stamp(query.since)),
        (f"{spec.time} < ?", _stamp(query.until)),
        (f"{spec.symbol} = ?", query.symbol),
        (f"{spec.strategy} = ?", query.strategy),
        (f"instr(lower({spec.text}), lower(?)) > 0", query.text),
    ):
        if value is not None:
            where.append(expr)
            params.append(value)
    clause = f" WHERE {' AND '.join(where)}" if where else ""
    sql = f"{spec.select}{clause} ORDER BY {spec.time}, 1, 2"
    if query.limit is not None:
        sql += " LIMIT ?"
        params.append(query.limit)
    return sql, params


def _stamp(value: datetime | None) -> str | None:
    # Kolom waktu journal adalah ISO UTC dengan offset; perbandingan teks setara urutan waktu.
    return None if value is None else value.astimezone(UTC).isoformat()


def _cell(spec: KindSpec, column: str, value: object) -> str:
    if value is None:
        return ""
    if column in spec.decimals:
        return to_db(from_db(str(value)))
    if column in spec.times:
        return iso_utc(str(value))
    text = str(value)
    if _HEX_ID.fullmatch(text):
        # Redaksi menyamarkan token >= 32 karakter; uuid bertanda hubung tetap bisa dirujuk.
        return f"{text[:8]}-{text[8:12]}-{text[12:16]}-{text[16:20]}-{text[20:]}"
    return redact(text)


def iso_utc(value: str) -> str:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)  # journal selalu menulis UTC
    return parsed.astimezone(UTC).isoformat()
