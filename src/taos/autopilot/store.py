"""Penulis `autopilot_state` + `autopilot_decisions` (state.db, A1 §4). Daemon dan CLI `off` saja;
`run_now` (operator, A1 §5.3) hanya memajukan `scheduler_jobs.next_run_at` job autopilot.

Menyala lagi setelah `halted`/`off` hanya oleh operator (A1 §2): `sync_state` di start daemon
menyalakan autopilot bila config `enabled: true` DAN (state belum ada, state terakhir `off` karena
config, atau operator menulis `autopilot.enabled` dari web sesudah state itu). Autopilot sendiri
tidak pernah menulis `on`.
"""

import hashlib
import json
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import cast

from taos.autopilot.view import (
    DISABLED,
    JOB_NAME,
    REQUESTED,
    RUN_NOW,
    RUN_NOW_GAP,
    RunNow,
    State,
    StateRow,
    Usage,
    decisions,
    last_changes,
    read_state,
    run_now_blocked,
    run_now_gap,
    usage,
)
from taos.journal import db
from taos.journal.db import transaction

MAX_TEXT = 600
MAX_PARAMS_JSON = 4000
# Batas nilai `params` (H1): JSON yang disimpan SELALU valid; tidak pernah dipotong di tengah.
MAX_KEYS, MAX_ITEMS, MAX_DEPTH, MAX_VALUE = 16, 16, 3, 200
ENABLED = "enabled in config.yaml"
ENABLE_PATH = "autopilot.enabled"


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Decision:
    cycle_id: str
    action: str
    verdict: str
    strategy: str | None = None
    params: Mapping[str, object] | None = None
    reason: str | None = None
    detail: str | None = None
    llm_model: str | None = None
    prompt_sha: str | None = None


def _bounded(value: object, depth: int = 0) -> object:  # noqa: PLR0911 - satu cabang per tipe
    """Salinan kecil yang selalu bisa di-JSON-kan: kunci/item/kedalaman/teks dibatasi."""
    if value is None or isinstance(value, (bool, int)):
        return value if not isinstance(value, int) or abs(value) < 10**18 else str(value)[:24]
    if isinstance(value, Decimal):
        return format(value, "f")[:40] if value.is_finite() and abs(value.adjusted()) <= 18 else "?"
    if isinstance(value, str):
        return value[:MAX_VALUE]
    if depth >= MAX_DEPTH:
        return "..."
    if isinstance(value, Mapping):
        items = list(cast("Mapping[object, object]", value).items())[:MAX_KEYS]
        return {str(k)[:64]: _bounded(v, depth + 1) for k, v in items}
    if isinstance(value, (list, tuple)):
        return [_bounded(v, depth + 1) for v in cast("list[object]", value)[:MAX_ITEMS]]
    return str(value)[:MAX_VALUE]


def _json(value: object) -> str:
    text = json.dumps(_bounded(value), separators=(",", ":"))
    return text if len(text) <= MAX_PARAMS_JSON else '{"truncated":true}'


def _clip(text: str | None) -> str | None:
    return None if text is None else text[:MAX_TEXT]


class AutopilotStore:
    def __init__(
        self, state_db: Path, profile: str, *, clock: Callable[[], datetime] = _utcnow
    ) -> None:
        self._path = state_db
        self._profile = profile
        self._clock = clock

    def _connect(self) -> sqlite3.Connection:
        return db.open_database(self._path, "state")

    def state(self) -> StateRow | None:
        with closing(self._connect()) as conn:
            return read_state(conn, self._profile)

    def set_state(self, state: State, reason: str) -> StateRow:
        since = self._clock().isoformat()
        with closing(self._connect()) as conn, transaction(conn):
            conn.execute(
                "INSERT INTO autopilot_state (profile, state, reason, since) VALUES (?, ?, ?, ?)"
                " ON CONFLICT (profile) DO UPDATE SET state = excluded.state,"
                " reason = excluded.reason, since = excluded.since",
                (self._profile, state, _clip(reason), since),
            )
        return StateRow(state, _clip(reason), since)

    def record(self, decision: Decision) -> int:
        with closing(self._connect()) as conn, transaction(conn):
            return _insert(conn, decision, self._clock())

    def run_now(self, cycle_id: str, by: str, *, gap: timedelta = RUN_NOW_GAP) -> RunNow:
        """Operator meminta siklus SEKARANG (A1 §5.3): hanya `next_run_at` job autopilot + satu
        baris `run_now`. Cek dan tulis dalam SATU transaksi (BEGIN IMMEDIATE): dua permintaan
        serentak tidak bisa sama-sama lolos batas 10 menit. State tidak pernah disentuh."""
        now = self._clock()
        with closing(self._connect()) as conn, transaction(conn):
            refused = run_now_blocked(conn, self._profile, now, gap)
            if refused is not None:
                return refused
            move_next_run(conn, now)
            _insert(conn, Decision(cycle_id, RUN_NOW, "applied",
                                   detail=f"run_now: cycle requested from {by}"), now)  # fmt: skip
        return RunNow(REQUESTED, "the scheduler starts the cycle within seconds", now)

    def usage(self) -> Usage:
        with closing(self._connect()) as conn:
            return usage(conn, self._clock())

    def last_changes(self) -> dict[str, datetime]:
        with closing(self._connect()) as conn:
            return last_changes(conn)

    def ensure_baseline(self, name: str, content: str) -> None:
        """Jangkar tune pertama (M1): sekali per strategi, tidak pernah ditimpa."""
        sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
        with closing(self._connect()) as conn, transaction(conn):
            conn.execute(
                "INSERT OR IGNORE INTO autopilot_baselines (strategy, sha256, content, created_at)"
                " VALUES (?, ?, ?, ?)",
                (name, sha, content, self._clock().isoformat()),
            )

    def last_restart(self) -> datetime | None:
        """Restart terakhir yang diminta autopilot dan diterima (pagar 30 menit)."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT MAX(at) FROM autopilot_decisions WHERE action = 'restart'"
                " AND verdict = 'applied'"
            ).fetchone()
        return None if row is None or row[0] is None else datetime.fromisoformat(str(row[0]))

    def recent(self, limit: int, *, cycles_only: bool = False) -> list[dict[str, object]]:
        with closing(self._connect()) as conn:
            return decisions(conn, limit, cycles_only=cycles_only)

    def enable_written_since(self, since: str) -> bool:
        """Operator menulis `autopilot.enabled` dari web (langsung/tertunda) sesudah `since`."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT paths FROM settings_changes WHERE created_at > ? AND kind IN"
                " ('settings_applied', 'settings_staged_applied')",
                (since,),
            ).fetchall()
        return any(ENABLE_PATH in _paths(r[0]) for r in rows)


def _insert(conn: sqlite3.Connection, decision: Decision, at: datetime) -> int:
    params = None if decision.params is None else _json(dict(decision.params))
    cursor = conn.execute(
        "INSERT INTO autopilot_decisions (cycle_id, at, action, strategy, params_json,"
        " reason, verdict, detail, llm_model, prompt_sha)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (decision.cycle_id, at.isoformat(), decision.action[:32], decision.strategy, params,
         _clip(decision.reason), decision.verdict, _clip(decision.detail), decision.llm_model,
         decision.prompt_sha),
    )  # fmt: skip
    return int(cursor.lastrowid or 0)


def move_next_run(conn: sqlite3.Connection, now: datetime) -> None:
    """Satu-satunya tulisan run-now ke jadwal: `next_run_at` job autopilot. `schedule` tetap
    (tanpa perencanaan ulang); penjadwal memajukannya lagi satu interval saat slot ini di-claim."""
    conn.execute(
        "UPDATE scheduler_jobs SET next_run_at = ?, updated_at = ? WHERE name = ?",
        (now.isoformat(), now.isoformat(), JOB_NAME),
    )


def _paths(raw: object) -> list[str]:
    try:
        found: object = json.loads(str(raw))
    except ValueError:
        return []
    if not isinstance(found, list):
        return []
    return [str(p) for p in cast("list[object]", found)]


def sync_state(store: AutopilotStore, enabled: bool) -> StateRow:
    """Start daemon: state mengikuti config, tanpa pernah membatalkan `halted`/`off` operator."""
    row = store.state()
    if not enabled:
        if row is not None and row.state == "off" and row.reason == DISABLED:
            return row
        return store.set_state("off", DISABLED)
    if row is None or (row.state == "off" and row.reason == DISABLED):
        return store.set_state("on", ENABLED)
    if row.state != "on" and row.since is not None and store.enable_written_since(row.since):
        return store.set_state("on", ENABLED)
    return row


def configured_gap(config_path: Path) -> timedelta:
    """Jeda run-now dari config.yaml saat permintaan (dev_mode = tanpa jeda). Berkas tak terbaca
    = jeda biasa (fail-closed)."""
    from taos.config.autopilot_schema import real_money  # noqa: PLC0415
    from taos.config.loader import ConfigError, parse_config  # noqa: PLC0415 - hanya jalur ini

    try:
        config = parse_config(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ConfigError):
        return RUN_NOW_GAP
    # Berlapis (review H): uang sungguhan tidak pernah tanpa jeda, apa pun isi berkas.
    return RUN_NOW_GAP if real_money(config) else run_now_gap(config.autopilot)
