"""Konteks satu permintaan API v1: profil yang sudah lolos isolasi, config, dan koneksi `mode=ro`.

Kegagalan membaca (DB belum ada, dikunci, belum dimigrasi, config rusak) menjadi `503 unavailable`
dengan pesan yang path absolutnya sudah diringkas; tidak pernah data karangan.
"""

import sqlite3
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from taos.config.loader import ConfigError, load_config
from taos.config.profile import ProfileError, ProfilePaths, profile_paths
from taos.config.schema import TaosConfig
from taos.dashboard import readonly
from taos.dashboard.apijson import ApiError
from taos.dashboard.collect import describe_error
from taos.dashboard.paging import parse_limit

_READ_ERRORS = (sqlite3.Error, OSError, ConfigError, ProfileError, readonly.SchemaNotReadyError)


def unavailable(message: str) -> ApiError:
    return ApiError(503, "unavailable", message)


@dataclass(frozen=True)
class Query:
    """Parameter query (nilai pertama per nama); nama yang tidak dikenal diabaikan."""

    values: Mapping[str, Sequence[str]]

    def get(self, name: str) -> str | None:
        found = self.values.get(name)
        return found[0] if found else None

    def choice(self, name: str, options: Sequence[str], default: str) -> str:
        value = self.get(name)
        if value is None:
            return default
        if value not in options:
            raise ApiError(400, "bad_request", f"{name} must be one of {', '.join(options)}")
        return value

    def limit(self, *, default: int = 50, maximum: int = 200) -> int:
        return parse_limit(self.get("limit"), default=default, maximum=maximum)

    def text(self, name: str, *, max_len: int = 64) -> str | None:
        value = self.get(name)
        if value is not None and (not value or len(value) > max_len or not value.isprintable()):
            raise ApiError(400, "bad_request", f"{name} is not valid")
        return value


@dataclass(frozen=True)
class ProfileContext:
    name: str
    paths: ProfilePaths
    config: TaosConfig
    conn: sqlite3.Connection
    now: datetime
    query: Query
    timeout_s: float


@dataclass(frozen=True)
class ProfileFiles:
    """Konteks route yang hanya membaca berkas profil (log), tanpa journal dan config."""

    name: str
    paths: ProfilePaths
    now: datetime
    query: Query


def open_files(name: str, *, now: datetime, query: Query) -> ProfileFiles:
    try:
        return ProfileFiles(name, profile_paths(name), now, query)
    except ProfileError:
        raise ApiError(404, "not_found", "not found") from None


def _config(paths: ProfilePaths) -> TaosConfig:
    try:
        return load_config(paths.config)
    except _READ_ERRORS as exc:
        raise unavailable(f"profile config is not readable: {describe_error(exc)}") from None


@contextmanager
def open_db(path: Path, kind: str, timeout_s: float) -> Generator[sqlite3.Connection]:
    """Koneksi hanya-baca yang skemanya terkini; selain itu 503."""
    try:
        conn = readonly.open_readonly(path, timeout_s=timeout_s)
    except FileNotFoundError:
        raise unavailable(f"{kind}.db does not exist yet; start `taos run` once") from None
    except _READ_ERRORS as exc:
        raise unavailable(f"{kind}.db is not readable: {describe_error(exc)}") from None
    try:
        try:
            readonly.require_current_schema(conn, "trades" if kind == "trades" else "state")
        except _READ_ERRORS as exc:
            raise unavailable(describe_error(exc)) from None
        yield conn
    finally:
        conn.close()


@contextmanager
def open_profile(
    name: str, *, now: datetime, query: Query, timeout_s: float
) -> Generator[ProfileContext]:
    try:
        paths = profile_paths(name)
    except ProfileError:
        raise ApiError(404, "not_found", "not found") from None
    config = _config(paths)
    with open_db(paths.trades_db, "trades", timeout_s) as conn:
        try:
            yield ProfileContext(name, paths, config, conn, now, query, timeout_s)
        except sqlite3.Error as exc:
            # DB sibuk/terkunci di tengah bacaan: 503, bukan 500.
            raise unavailable(f"journal is busy or unreadable: {describe_error(exc)}") from None
