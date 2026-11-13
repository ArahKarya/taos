"""Registri percobaan strategi (Q1 §2, B64) di state.db.

Jumlah percobaan = jumlah konfigurasi BERBEDA yang pernah dinilai untuk satu nama strategi:
`configs` dijumlah per pasangan unik (spec_sha, grid_key). Menjalankan ulang hal yang sama
bukan hipotesis baru, jadi tidak menambah hitungan. Append-only: tidak ada API ubah/hapus,
karena percobaan yang "dilupakan" membuat koreksi p terlalu longgar.
"""

import hashlib
import sqlite3
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from taos.journal.db import transaction

__all__ = [
    "Trial",
    "count_trials",
    "count_trials_with",
    "grid_key",
    "list_trials",
    "record_trial",
    "spec_sha",
]

Kind = Literal["run", "sweep", "walkforward"]
Source = Literal["cli", "web"]
LIST_LIMIT = 500

_COUNT = (
    "SELECT COALESCE(SUM(configs), 0) FROM (SELECT MAX(configs) AS configs FROM strategy_trials"
    " WHERE strategy = ? GROUP BY spec_sha, grid_key)"
)
_GROUPS = (
    "SELECT spec_sha, grid_key, MAX(configs) FROM strategy_trials WHERE strategy = ?"
    " GROUP BY spec_sha, grid_key"
)
_LIST = (
    "SELECT id, strategy, spec_sha, grid_key, configs, kind, source, period, at"
    " FROM strategy_trials WHERE (? IS NULL OR strategy = ?) ORDER BY at, rowid LIMIT ?"
)
_COLUMNS = ("id", "strategy", "spec_sha", "grid_key", "configs", "kind", "source", "period", "at")


@dataclass(frozen=True)
class Trial:
    strategy: str
    spec_sha: str
    grid_key: str
    configs: int
    kind: Kind
    source: Source
    period: str  # "from/to"


def spec_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def grid_key(grid: Mapping[str, Sequence[str]]) -> str:
    """Bentuk kanonis grid: urutan jalur dan nilai tidak mengubah kuncinya."""
    return ";".join(f"{path}={','.join(sorted(values))}" for path, values in sorted(grid.items()))


def record_trial(conn: sqlite3.Connection, trial: Trial, *, now: datetime) -> None:
    with transaction(conn):
        conn.execute(
            "INSERT INTO strategy_trials (id, strategy, spec_sha, grid_key, configs, kind, source,"
            " period, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (f"tr-{uuid.uuid4().hex}", trial.strategy, trial.spec_sha, trial.grid_key,
             trial.configs, trial.kind, trial.source, trial.period, now.isoformat()),
        )  # fmt: skip


def count_trials(conn: sqlite3.Connection, strategy: str) -> int:
    row = conn.execute(_COUNT, (strategy,)).fetchone()
    return max(1, int(row[0]) if row else 0)


def count_trials_with(conn: sqlite3.Connection, trial: Trial) -> int:
    """`count_trials` seakan `trial` sudah dicatat: hasil backtest melaporkan p yang sudah
    menghitung percobaan yang sedang berjalan, tanpa menulis apa pun."""
    groups: dict[tuple[str, str], int] = {
        (str(sha), str(grid)): int(configs)
        for sha, grid, configs in conn.execute(_GROUPS, (trial.strategy,)).fetchall()
    }
    key = (trial.spec_sha, trial.grid_key)
    groups[key] = max(groups.get(key, 0), trial.configs)
    return max(1, sum(groups.values()))


def list_trials(conn: sqlite3.Connection, strategy: str | None = None) -> list[dict[str, object]]:
    rows = conn.execute(_LIST, (strategy, strategy, LIST_LIMIT)).fetchall()
    return [dict(zip(_COLUMNS, row, strict=True)) for row in rows]
