"""Percobaan job backtest web (Q1 §2, B64): DAEMON yang mencatat, dari blok JSON `trial` anak.

Anak dijalankan dengan `--no-record` dan tidak pernah menulis state.db. Keluarannya tetap data dari
proses lain, jadi setiap field divalidasi sebelum masuk registri; blok yang cacat ditolak dan
dicatat di log (job tetap `done`: hasilnya sah, hanya percobaannya yang tidak terdaftar).
"""

import logging
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from taos.backtest.grid import MAX_COMBINATIONS
from taos.eval.trials import Kind, Trial, record_trial
from taos.journal import db

__all__ = ["record_web_trial", "trial_from_result"]

_log = logging.getLogger("taos.webactions")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_KINDS: frozenset[str] = frozenset({"run", "walkforward"})  # sweep tidak ditawarkan di web
MAX_GRID_KEY = 4096


def trial_from_result(result: object, strategy: str, mode: str) -> tuple[Trial | None, str]:
    """(Trial, "") bila blok `trial` sah untuk job ini; (None, alasan) bila tidak."""
    if not isinstance(result, dict):
        return None, "result is not an object"
    data = cast("dict[str, Any]", result)
    block: object = data.get("trial")
    if not isinstance(block, dict):
        return None, "missing trial block"
    trial = cast("dict[str, object]", block)
    if data.get("strategy") != strategy:
        return None, "strategy does not match the job"
    sha, grid, configs, kind = (trial.get(k) for k in ("spec_sha", "grid_key", "configs", "kind"))
    reason = _invalid(sha, grid, configs, kind, mode)
    if reason:
        return None, reason
    period = _period(data.get("from"), data.get("to"))
    if period is None:
        return None, "bad period"
    return Trial(strategy, str(sha), str(grid), cast("int", configs), cast("Kind", kind), "web",
                 period), ""  # fmt: skip


def _invalid(sha: object, grid: object, configs: object, kind: object, mode: str) -> str:
    if not isinstance(sha, str) or not _SHA.match(sha):
        return "spec_sha is not 64 lowercase hex"
    if not isinstance(grid, str) or len(grid) > MAX_GRID_KEY:
        return "bad grid_key"
    # bool adalah subclass int: `true` bukan jumlah konfigurasi.
    if isinstance(configs, bool) or not isinstance(configs, int):
        return "configs is not an integer"
    if not 1 <= configs <= MAX_COMBINATIONS:
        return f"configs outside 1..{MAX_COMBINATIONS}"
    if kind not in _KINDS or kind != mode:
        return "kind does not match the job mode"
    return ""


def _period(start: object, end: object) -> str | None:
    if not isinstance(start, str) or not isinstance(end, str):
        return None
    try:
        datetime.fromisoformat(start)
        datetime.fromisoformat(end)
    except ValueError:
        return None
    return f"{start}/{end}"


def record_web_trial(  # noqa: PLR0913 - job, hasil, dan tempat mencatat
    state_db: Path, job_id: str, result: object, *, strategy: str, mode: str, now: datetime
) -> bool:
    trial, reason = trial_from_result(result, strategy, mode)
    if trial is None:
        _log.warning("backtest job %s: trial block rejected (%s); not recorded", job_id, reason)
        return False
    try:
        with closing(db.open_database(state_db, "state")) as conn:
            record_trial(conn, trial, now=now)
    except (sqlite3.Error, db.SchemaTooNewError, OSError) as exc:
        _log.warning("backtest job %s: trial not recorded (%s)", job_id, type(exc).__name__)
        return False
    return True
