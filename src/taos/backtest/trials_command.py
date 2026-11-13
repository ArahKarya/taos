"""`taos backtest trials --profile P [--strategy S] [--json]` (Q1 §2, B64): hanya membaca.

state.db dibuka `mode=ro`: daftar tidak membuat DB maupun menjalankan migrasi. Total per strategi
memakai aturan hitung yang sama dengan koreksi p (configs per (spec_sha, grid_key) unik).
"""

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing

from taos.backtest.trial_log import open_readonly
from taos.config.profile import ProfileError, profile_paths
from taos.eval.trials import count_trials, list_trials

__all__ = ["trials_profile"]

_SHA_SHOWN = 12


def trials_profile(
    profile: str,
    strategy: str | None,
    *,
    write: Callable[[str], None] = print,
    as_json: bool = False,
) -> int:
    try:
        paths = profile_paths(profile)
        if not paths.config.exists():
            raise ProfileError(f"profile '{profile}' not found")
        rows, totals = _read(open_readonly(paths), strategy)
    except (ProfileError, sqlite3.Error) as exc:
        write(f"Error: {exc}")
        return 1
    if as_json:
        write(json.dumps({"profile": profile, "trials": rows, "totals": totals}, indent=2))
        return 0
    write(f"Trials · profile {profile} · {len(rows)} recorded")
    write_rows = (_line(row) for row in rows)
    for line in write_rows:
        write(line)
    for name, total in totals.items():
        write(f"{name}: {total} trials (distinct spec + grid)")
    return 0


def _read(
    conn: sqlite3.Connection | None, strategy: str | None
) -> tuple[list[dict[str, object]], dict[str, int]]:
    if conn is None:
        return [], {}
    with closing(conn):
        rows = list_trials(conn, strategy)
        names = sorted({str(r["strategy"]) for r in rows})
        return rows, {name: count_trials(conn, name) for name in names}


def _line(row: dict[str, object]) -> str:
    grid = row["grid_key"] or "(as written)"
    return (
        f"  {row['at']} {row['strategy']} {row['kind']} ({row['source']}) · {row['configs']}"
        f" configs · spec {str(row['spec_sha'])[:_SHA_SHOWN]} · grid {grid} · {row['period']}"
    )
