"""Bacaan autopilot (A1 §4-5) dari satu koneksi state.db: dipakai daemon, CLI, dan dashboard.

Modul murni-SQL tanpa penulis dan tanpa impor berat: dashboard memanggilnya dengan koneksi
`mode=ro`. Kuota dihitung per hari WIB (sama dengan budget LLM): aksi pengubah (`activate`,
`pause`, `tune`) dan backtest yang diterapkan ATAU gagal di eksekutor (sudah dicoba = terpakai).
"""

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, cast, overload

from taos.config.autopilot_schema import AutopilotConfig

State = Literal["off", "on", "halted"]
CHANGING = ("activate", "pause", "tune")
COUNTED = ("applied", "failed")
FAST_FAILURE_S = 60
WIB = timedelta(hours=7)
JOB_NAME = "autopilot"
MAX_DECISIONS = 50
DISABLED = "disabled in config.yaml (autopilot.enabled: false)"
NEVER = "autopilot has not run on this profile yet"


@dataclass(frozen=True)
class StateRow:
    state: State
    reason: str | None
    since: str | None


@dataclass(frozen=True)
class Usage:
    actions: int
    backtests: int


def day_start(now: datetime) -> datetime:
    """Awal hari WIB (UTC) yang memuat `now`."""
    local = now.astimezone(UTC) + WIB
    return local.replace(hour=0, minute=0, second=0, microsecond=0) - WIB


def zulu(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def read_state(conn: sqlite3.Connection, profile: str) -> StateRow | None:
    row = conn.execute(
        "SELECT state, reason, since FROM autopilot_state WHERE profile = ?", (profile,)
    ).fetchone()
    if row is None:
        return None
    return StateRow(cast("State", row[0]), row[1], row[2])


def usage(conn: sqlite3.Connection, now: datetime) -> Usage:
    start = day_start(now).isoformat()
    marks = ", ".join("?" * len(CHANGING))
    verdicts = ", ".join("?" * len(COUNTED))
    actions = conn.execute(
        f"SELECT COUNT(*) FROM autopilot_decisions WHERE at >= ? AND action IN ({marks})"  # noqa: S608
        f" AND verdict IN ({verdicts})",
        (start, *CHANGING, *COUNTED),
    ).fetchone()[0]
    backtests = conn.execute(
        "SELECT COUNT(*) FROM autopilot_decisions WHERE at >= ?"  # noqa: S608 - penanda tetap
        f" AND action = 'backtest' AND verdict IN ({verdicts})",
        (start, *COUNTED),
    ).fetchone()[0]
    # Job autopilot yang gagal CEPAT (mis. profil tanpa venue paper) mengembalikan kuotanya;
    # kegagalan sesudah lama berjalan dan timeout tetap dihitung karena memakai waktu mesin
    # (review M1). Pengulangan dibatasi validator.
    refunds = conn.execute(
        "SELECT COUNT(*) FROM backtest_jobs WHERE requested_by = 'autopilot'"
        " AND status = 'failed' AND created_at >= ?"
        " AND (julianday(finished_at) - julianday(started_at)) * 86400 < ?",
        (start, FAST_FAILURE_S),
    ).fetchone()[0]
    return Usage(int(actions), max(int(backtests) - int(refunds), 0))


def last_changes(conn: sqlite3.Connection) -> dict[str, datetime]:
    """Aksi pengubah terakhir (diterapkan/gagal) per strategi: dasar cooldown."""
    marks = ", ".join("?" * len(CHANGING))
    rows = conn.execute(
        f"SELECT strategy, MAX(at) FROM autopilot_decisions WHERE strategy IS NOT NULL"  # noqa: S608
        f" AND action IN ({marks}) AND verdict IN ('applied', 'failed') GROUP BY strategy",
        CHANGING,
    ).fetchall()
    return {str(r[0]): datetime.fromisoformat(str(r[1])) for r in rows}


def decisions(
    conn: sqlite3.Connection, limit: int = MAX_DECISIONS, *, cycles_only: bool = False
) -> list[dict[str, object]]:
    """`cycles_only`: tanpa permintaan `run_now` operator (bukan keputusan autopilot, review L3)."""
    skip = RUN_NOW if cycles_only else ""
    rows = conn.execute(
        "SELECT id, cycle_id, at, action, strategy, params_json, reason, verdict, detail"
        " FROM autopilot_decisions WHERE action != ? ORDER BY at DESC, id DESC LIMIT ?",
        (skip, min(limit, MAX_DECISIONS)),
    ).fetchall()
    return [_decision(r) for r in rows]


def _decision(row: tuple[object, ...]) -> dict[str, object]:
    did, cycle, at, action, strategy, params, reason, verdict, detail = row
    return {
        "id": int(cast("int", did)), "cycle_id": safe_text(str(cycle), 64), "at": _iso(str(at)),
        "action": safe_text(str(action), 32), "strategy": safe_text(strategy, 64),
        "params": _params(params), "reason": safe_text(reason, 600),
        "verdict": safe_text(str(verdict), 16), "detail": safe_text(detail, 600),
    }  # fmt: skip


UNREADABLE: dict[str, object] = {"unreadable": True}


def _params(raw: object) -> dict[str, object] | None:
    """Baris lama/rusak tidak pernah merusak pembaca (H1): JSON cacat = penanda `unreadable`."""
    if not raw:
        return None
    try:
        loaded: object = json.loads(str(raw))
    except ValueError:
        return dict(UNREADABLE)
    return cast("dict[str, object]", loaded) if isinstance(loaded, dict) else None


@overload
def safe_text(value: str, limit: int) -> str: ...
@overload
def safe_text(value: object, limit: int) -> str | None: ...
def safe_text(value: object, limit: int) -> str | None:
    """Teks tanpa karakter kontrol (ESC dari urutan ANSI ikut hilang), dipotong ke `limit`."""
    if value is None:
        return None
    return "".join(c for c in str(value) if c.isprintable())[:limit]


def _iso(text: str) -> str:
    try:
        return zulu(datetime.fromisoformat(text))
    except ValueError:
        return text


def next_cycle(conn: sqlite3.Connection) -> str | None:
    row = conn.execute(
        "SELECT next_run_at FROM scheduler_jobs WHERE name = ?", (JOB_NAME,)
    ).fetchone()
    return None if row is None or row[0] is None else _iso(str(row[0]))


SYSTEM_ROWS = frozenset({"hold", "skip", "halt", "off", "invalid_output", "restart", "run_now"})
DAY = timedelta(hours=24)


def daily_line(conn: sqlite3.Connection, profile: str, now: datetime) -> str | None:
    """Baris laporan 07:00: state + aksi 24 jam terakhir; None bila autopilot tak pernah dipakai."""
    found = read_state(conn, profile)
    end = now.astimezone(UTC)
    rows = conn.execute(
        "SELECT action, verdict, COUNT(*) FROM autopilot_decisions WHERE at >= ? AND at < ?"
        " GROUP BY action, verdict",
        ((end - DAY).isoformat(), end.isoformat()),
    ).fetchall()
    if (found is None or found.state == "off") and not rows:
        return None
    state = "off" if found is None else found.state
    if found is not None and found.state == "halted":
        state = f"halted ({found.reason})"
    return f"Autopilot: {state} · last 24 h: {_tally(rows)}"


TALLY = ("applied", "rejected", "failed", "invalid model output", "daemon restart")


def _tally(rows: list[tuple[object, ...]]) -> str:
    counts: dict[str, int] = dict.fromkeys(TALLY, 0)
    for action, verdict, n in rows:
        label = _label(str(action), str(verdict))
        if label is not None:
            counts[label] += int(cast("int", n))
    return ", ".join(f"{counts[k]} {k}" for k in TALLY if counts[k]) or "no actions"


def _label(action: str, verdict: str) -> str | None:
    """Aksi katalog per verdict; baris sistem hanya output model ditolak dan restart diterapkan."""
    if action == "invalid_output":
        return "invalid model output"
    if action == "restart":
        return "daemon restart" if verdict == "applied" else None
    if action in SYSTEM_ROWS or verdict not in TALLY:
        return None
    return verdict


def autopilot_view(
    conn: sqlite3.Connection, profile: str, config: AutopilotConfig, now: datetime
) -> dict[str, object]:
    """Bentuk `GET /api/v1/profiles/{p}/autopilot` dan `taos autopilot status --json`."""
    found = read_state(conn, profile)
    if found is None:
        found = StateRow("off", NEVER if config.enabled else DISABLED, None)
    used = usage(conn, now)
    return {
        "state": found.state,
        "reason": found.reason,
        "since": None if found.since is None else _iso(found.since),
        "next_cycle_at": next_cycle(conn) if found.state == "on" else None,
        "quota": _quota(used, config),
        "run_now": run_now_view(conn, profile, now, run_now_gap(config)),
        "dev_mode": config.dev_mode,
        "decisions": decisions(conn),
    }


def _quota(used: Usage, config: AutopilotConfig) -> dict[str, int]:
    return {
        "actions_used": used.actions, "actions_max": config.max_actions_per_day,
        "backtests_used": used.backtests, "backtests_max": config.max_backtests_per_day,
    }  # fmt: skip


# --- run-now (A1 §5.3): operator meminta siklus sekarang ----------------------------------------
# Penulisnya `AutopilotStore.run_now`; aturan bacanya di sini agar dashboard (`mode=ro`) dan
# penulis memakai pagar yang SAMA.

RUN_NOW_GAP = timedelta(minutes=10)
# = `taos jobs` (scheduler.report): 'running' lebih lama dari ini = proses mati di tengah job.
RUNNING_MAX = timedelta(hours=1)
RUN_NOW = "run_now"
REQUESTED = "requested"
# Status ledger yang berarti siklus benar-benar dimulai (missed/skipped tidak menjalankan apa pun).
_STARTED = ("running", "ok", "error")


@dataclass(frozen=True)
class RunNow:
    """`code` = `requested` (`at` = next_run_at baru) atau kode penolakan (`at` = boleh lagi)."""

    code: str
    detail: str
    at: datetime | None = None

    @property
    def ok(self) -> bool:
        return self.code == REQUESTED


def run_now_gap(config: AutopilotConfig) -> timedelta:
    """dev_mode (hanya bukan uang sungguhan, dijaga loader): tanpa jeda; siklus yang sedang
    berjalan tetap tidak pernah ditumpuk."""
    return timedelta(0) if config.dev_mode else RUN_NOW_GAP


def run_now_blocked(
    conn: sqlite3.Connection, profile: str, now: datetime, gap: timedelta = RUN_NOW_GAP
) -> RunNow | None:
    """Alasan menolak permintaan siklus sekarang, atau None (boleh)."""
    found = read_state(conn, profile)
    if found is None or found.state != "on":
        state = "off" if found is None else found.state
        return RunNow("autopilot_not_on", f"autopilot is {state}; run-now never turns it on")
    if conn.execute("SELECT 1 FROM scheduler_jobs WHERE name = ?", (JOB_NAME,)).fetchone() is None:
        return RunNow("not_scheduled", "the daemon has not scheduled the autopilot job (taos run)")
    if _running_since(conn, now - RUNNING_MAX):
        return RunNow("cycle_running", "an autopilot cycle is running now")
    last = _last_start(conn)
    if last is not None and now - last < gap:
        until = last + gap
        return RunNow("too_soon", f"a cycle ran or was requested at {zulu(last)}; next request"
                      f" allowed from {zulu(until)}", until)  # fmt: skip
    return None


def _running_since(conn: sqlite3.Connection, since: datetime) -> bool:
    rows = conn.execute(
        "SELECT started_at FROM scheduler_runs WHERE job = ? AND status = 'running'", (JOB_NAME,)
    ).fetchall()
    return any(_moment(r[0]) >= since for r in rows)


def _last_start(conn: sqlite3.Connection) -> datetime | None:
    """Siklus terakhir yang dimulai penjadwal, atau permintaan `run_now` terakhir yang diterima."""
    marks = ", ".join("?" * len(_STARTED))
    runs = conn.execute(
        f"SELECT started_at FROM scheduler_runs WHERE job = ? AND status IN ({marks})",  # noqa: S608
        (JOB_NAME, *_STARTED),
    ).fetchall()
    asks = conn.execute(
        "SELECT at FROM autopilot_decisions WHERE action = ? AND verdict = 'applied'", (RUN_NOW,)
    ).fetchall()
    found = [_moment(r[0]) for r in (*runs, *asks)]
    return max(found) if found else None


def _moment(raw: object) -> datetime:
    # Dibandingkan sebagai datetime (bukan teks): ledger dan keputusan memakai jam berbeda.
    # Baris lama tanpa zona waktu = UTC (review L4: TypeError di max() mematahkan GET).
    found = datetime.fromisoformat(str(raw))
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def run_now_view(
    conn: sqlite3.Connection, profile: str, now: datetime, gap: timedelta = RUN_NOW_GAP
) -> dict[str, object]:
    """Bagian `run_now` dari `GET autopilot`: tombol dashboard dinonaktifkan dengan kode ini."""
    found = run_now_blocked(conn, profile, now, gap)
    if found is None:
        return {"allowed": True, "code": None, "available_at": None}
    at = None if found.at is None else zulu(found.at)
    return {"allowed": False, "code": found.code, "available_at": at}
