"""Mengumpulkan fakta siklus (A1 §2.2) dari berkas profil, trades.db, dan state.db (hanya baca).

Satu-satunya sumber: strategi yang lolos skema (`load_strategies`), journal sendiri, signifikansi
live Q1 (fungsi dari perakitan daemon), job backtest web yang selesai, dan keputusan autopilot.
"""

import hashlib
import json
import sqlite3
from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import cast

from taos.autopilot.evidence import (
    SIG_KEYS,
    SUMMARY_KEYS,
    Proof,
    StrategyData,
    evidence_ok,
    iso,
    numbers,
)
from taos.autopilot.overfit_gate import (
    LAST_K,
    MIN_WINDOW_DAYS,
    OverfitFacts,
    parse_overfit,
    redeflated_probability,
)
from taos.autopilot.store import AutopilotStore
from taos.autopilot.validator import Facts, StrategyView
from taos.config.autopilot_schema import real_money
from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig, trading_venue
from taos.skills.loader import load_strategies

WINDOWS = (30, 180)
# Lantai biaya bukti anti-overfitting: fee bawaan konservatif bila wiring tak memberi fee venue,
# dan slippage bawaan CLI backtest. Bukti dengan biaya lebih rendah tidak dihitung.
FALLBACK_FEE_BPS = Decimal(10)
MIN_SLIPPAGE_BPS = Decimal(5)
PREVIOUS = 20
_CLOSED = (
    "SELECT t.realized_pnl FROM trades t WHERE t.closed_at IS NOT NULL AND t.closed_at >= ?"
    " AND t.strategy_id IN (SELECT id FROM strategies WHERE name = ?)"
)
_JOBS = (
    "SELECT mode, params, finished_at, summary, result FROM backtest_jobs WHERE strategy = ?"
    " AND status = 'done' ORDER BY created_at DESC LIMIT 20"
)

_FINAL = (
    "SELECT mode, status, COALESCE(finished_at, created_at) FROM backtest_jobs WHERE strategy = ?"
    " AND status IN ('done', 'failed', 'timeout') ORDER BY created_at DESC LIMIT 20"
)
_FAILED = frozenset({"failed", "timeout"})
MODES = ("run", "walkforward")

_OVERFIT_JOBS = (
    "SELECT mode, params, finished_at, result FROM backtest_jobs WHERE strategy = ?"
    " AND status = 'done' ORDER BY created_at DESC LIMIT 200"
)
_BUSY = "SELECT 1 FROM backtest_jobs WHERE status IN ('queued', 'running') LIMIT 1"


def _backtest_busy(state: sqlite3.Connection) -> bool:
    return state.execute(_BUSY).fetchone() is not None


_OPERATOR_VERSION = (
    "SELECT content FROM strategy_versions WHERE name = ? AND kind != 'staged'"
    " AND (login IS NULL OR login != 'autopilot') ORDER BY id DESC LIMIT 1"
)
_STATUS_ACTS = (
    "SELECT action, login, result FROM ui_actions WHERE status = 'done' AND action IN"
    " ('strategy-pause', 'strategy-unpause', 'strategy-archive', 'strategy-restore',"
    " 'strategy-activate') ORDER BY created_at, rowid"
)
OPERATOR_STOPS = frozenset({"strategy-pause", "strategy-archive"})

type Significance = Callable[[str], Mapping[str, object] | None]


@dataclass(frozen=True)
class Gathered:
    facts: Facts
    data: Mapping[str, StrategyData]
    previous: list[dict[str, object]]


def is_real_money(config: TaosConfig) -> bool:
    """Uang sungguhan: live_micro/live di venue yang BUKAN testnet (testnet = bukan uang)."""
    return real_money(config)


def has_paper_venue(config: TaosConfig) -> bool:
    """Mesin backtest mensimulasikan order di venue `paper` (runtime.paper_venue_name)."""
    return any(venue.type == "paper" for venue in config.venues.values())


def load_views(skills: Path) -> dict[str, StrategyView]:
    views: dict[str, StrategyView] = {}
    for strategy in load_strategies(skills).strategies:
        try:
            raw = strategy.path.read_bytes()
            text = raw.decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        views[strategy.spec.name] = StrategyView(strategy.spec.name, strategy.spec, text,
                                                 hashlib.sha256(raw).hexdigest())  # fmt: skip
    return views


@contextmanager
def _readonly(path: Path) -> Generator[sqlite3.Connection | None]:
    if not path.is_file():
        yield None
        return
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        yield conn
    finally:
        conn.close()


def journal_metrics(conn: sqlite3.Connection | None, name: str, now: datetime) -> dict[str, object]:
    out: dict[str, object] = {}
    for days in WINDOWS:
        rows = [] if conn is None else conn.execute(
            _CLOSED, ((now - timedelta(days=days)).isoformat(), name)
        ).fetchall()  # fmt: skip
        pnl = [_decimal(r[0]) for r in rows]
        net = sum((p for p in pnl if p is not None), Decimal(0))
        out[f"{days}d"] = {"closed_trades": len(pnl),
                           "wins": sum(1 for p in pnl if p is not None and p > 0),
                           "net_pnl": format(net, "f")}  # fmt: skip
    return out


def _decimal(value: object) -> Decimal | None:
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def latest_backtests(conn: sqlite3.Connection | None, name: str) -> dict[str, object]:
    found: dict[str, object] = {"run": None, "walkforward": None}
    rows = [] if conn is None else conn.execute(_JOBS, (name,)).fetchall()
    for mode, params, finished, summary, result in rows:
        if mode in found and found[mode] is None:
            found[str(mode)] = _job(params, finished, summary, result)
    failed = last_failed(conn, name)
    found["last_failed"] = {m: None if at is None else iso(at) for m, at in failed.items()}
    return found


def _final_jobs(conn: sqlite3.Connection | None, name: str) -> dict[str, tuple[bool, object]]:
    """Per mode: (job final terbaru gagal/timeout?, waktu mentahnya)."""
    rows: list[tuple[object, object, object]] = (
        [] if conn is None else conn.execute(_FINAL, (name,)).fetchall()
    )
    out: dict[str, tuple[bool, object]] = {}
    for raw_mode, status, finished in rows:
        mode = str(raw_mode)
        if mode in MODES and mode not in out:
            out[mode] = (status in _FAILED, finished)
    return out


def _aware(value: object) -> datetime | None:
    at = _when(value)
    return at if at is None or at.tzinfo else at.replace(tzinfo=UTC)


def last_failed(conn: sqlite3.Connection | None, name: str) -> dict[str, datetime | None]:
    """Per mode: kapan job terakhir gagal/timeout, bila job final TERBARU mode itu gagal.
    Hanya waktu, tanpa teks error (keluaran anak = teks bebas, tidak masuk prompt)."""
    jobs = _final_jobs(conn, name)
    return {
        mode: _aware(jobs[mode][1]) if mode in jobs and jobs[mode][0] else None for mode in MODES
    }


def failed_recently(
    conn: sqlite3.Connection, names: Iterable[str], now: datetime, hours: int
) -> frozenset[tuple[str, str]]:
    """Fail-closed (review M2): waktu yang tak terbaca atau di masa depan dianggap baru gagal."""
    window = timedelta(hours=hours)
    blocked: set[tuple[str, str]] = set()
    for name in names:
        for mode, (failed, raw) in _final_jobs(conn, name).items():
            at = _aware(raw)
            if failed and (at is None or now - at <= window):
                blocked.add((name, mode))
    return frozenset(blocked)


def _load(raw: object) -> dict[str, object]:
    try:
        value: object = json.loads(str(raw)) if raw else {}
    except ValueError:
        return {}
    return cast("dict[str, object]", value) if isinstance(value, dict) else {}


def proofs(conn: sqlite3.Connection | None, name: str) -> tuple[Proof, ...]:
    """Walk-forward selesai dengan versi yang diuji (`result.trial.spec_sha`, H2)."""
    rows = [] if conn is None else conn.execute(_JOBS, (name,)).fetchall()
    found: list[Proof] = []
    for mode, _params, finished, _summary, result in rows:
        if mode != "walkforward":
            continue
        loaded = _load(result)
        trial, sig = loaded.get("trial"), loaded.get("significance")
        sha = cast("dict[str, object]", trial).get("spec_sha") if isinstance(trial, dict) else None
        found.append(
            Proof(
                sha if isinstance(sha, str) else None,
                _when(finished),
                cast("dict[str, object]", sig) if isinstance(sig, dict) else None,
            )
        )
    return tuple(found)


def _jobs_for(
    conn: sqlite3.Connection | None, name: str, sha: str
) -> list[tuple[str, dict[str, object], dict[str, object], datetime | None]]:
    """Job done (run/walkforward) strategi ini atas teks PERSIS `sha`, terbaru dulu:
    (mode, params, hasil, waktu selesai). Versi lain tidak pernah ikut (tune = bukti gugur)."""
    rows = [] if conn is None else conn.execute(_OVERFIT_JOBS, (name,)).fetchall()
    found: list[tuple[str, dict[str, object], dict[str, object], datetime | None]] = []
    for mode, params, finished, result in rows:
        loaded = _load(result)
        trial = loaded.get("trial")
        spec = cast("dict[str, object]", trial).get("spec_sha") if isinstance(trial, dict) else None
        if mode in MODES and spec == sha:
            found.append((str(mode), _load(params), loaded, _aware(finished)))
    return found


def _worst(parts: list[OverfitFacts]) -> OverfitFacts:
    """Agregat konservatif: sisi terburuk tiap angka (angka hilang = hilang di agregat)."""

    def pick(
        values: list[Decimal | None], best: Callable[[list[Decimal]], Decimal]
    ) -> Decimal | None:
        known = [v for v in values if v is not None]
        return best(known) if len(known) == len(values) else None

    times = [p.finished_at for p in parts]
    return OverfitFacts(
        min(p.trades for p in parts),
        pick([p.dsr_probability for p in parts], min),
        pick([p.mc_p95_drawdown_pct for p in parts], max),
        pick([p.fee_bps for p in parts], min),
        pick([p.slippage_bps for p in parts], min),
        None if any(t is None for t in times) else min(t for t in times if t is not None),
    )


def overfit_facts(
    conn: sqlite3.Connection | None, name: str, sha: str, *, real_money: bool
) -> OverfitFacts | None:
    """Bukti anti-overfitting untuk teks `sha` (fail-closed: tanpa bukti = None).

    Uang sungguhan: HANYA walk-forward (out-of-sample) dengan jendela >= `MIN_WINDOW_DAYS`, dan
    yang terburuk dari `LAST_K` job terakhir menentukan. Selain itu (advisori): job run/walkforward
    terbaru. Tiap jendela backtest berbeda (from, to) untuk sha yang sama di atas satu menambah
    jumlah percobaan DSR (`redeflated_probability`): mengulang backtest di jendela lain sampai
    lolos tidak gratis. Hanya 200 job terakhir strategi yang dihitung.
    """
    jobs = _jobs_for(conn, name, sha)
    windows = {(p.get("from"), p.get("to")) for _m, p, _r, _t in jobs}
    extra = max(0, len(windows) - 1)
    picked: list[OverfitFacts] = []
    for mode, params, result, finished in jobs:
        block = result.get("overfit")
        parsed = parse_overfit(block)
        days = _days(params.get("from"), params.get("to"))
        if parsed is None or (
            real_money and (mode != "walkforward" or (days or 0) < MIN_WINDOW_DAYS)
        ):
            continue
        again = (
            redeflated_probability(block, extra)
            if extra and parsed.dsr_probability is not None
            else None
        )
        picked.append(
            replace(
                parsed,
                finished_at=finished,
                dsr_probability=again if again is not None else parsed.dsr_probability,
            )
        )
        if len(picked) >= (LAST_K if real_money else 1):
            break
    return _worst(picked) if picked else None


def _when(value: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def _job(params: object, finished: object, summary: object, result: object) -> dict[str, object]:
    stored = _load(params)
    sig = _load(result).get("significance")
    return {
        "finished_at": iso(datetime.fromisoformat(str(finished))) if finished else None,
        "days": _days(stored.get("from"), stored.get("to")),
        "summary": numbers({**_rejections(_load(result)), **_load(summary)}, SUMMARY_KEYS),
        "significance": numbers(cast("dict[str, object]", sig), SIG_KEYS)
        if isinstance(sig, dict) else None,
    }  # fmt: skip


def _rejections(result: dict[str, object]) -> dict[str, object]:
    """Jumlah sinyal/ditolak dari hasil lengkap (job lama tanpa angka ini di ringkasan)."""
    signals, rejections = result.get("signals"), result.get("rejections")
    if (
        isinstance(signals, bool)
        or not isinstance(signals, int)
        or not isinstance(rejections, list)
    ):
        return {}
    return {"signals": str(signals), "rejected": str(len(cast("list[object]", rejections)))}


def _days(start: object, end: object) -> int | None:
    try:
        return (date.fromisoformat(str(end)) - date.fromisoformat(str(start))).days
    except ValueError:
        return None


def _live(significance: Significance, name: str) -> Mapping[str, object] | None:
    try:
        return significance(name)
    except Exception:  # bukti yang tak terbaca = tidak ada bukti (fail-closed untuk uang)
        return None


def gather(  # noqa: PLR0913 - fakta siklus + lantai biaya opsional
    paths: ProfilePaths,
    config: TaosConfig,
    store: AutopilotStore,
    significance: Significance,
    now: datetime,
    *,
    min_fee_bps: Decimal | None = None,
) -> Gathered:
    used = store.usage()  # juga memastikan migrasi state.db sebelum dibaca mode=ro
    views = load_views(paths.skills)
    data: dict[str, StrategyData] = {}
    with _readonly(paths.trades_db) as trades, closing(_state(paths)) as state:
        for name in views:
            data[name] = StrategyData(
                journal_metrics(trades, name, now), _live(significance, name),
                latest_backtests(state, name), proofs(state, name),
            )  # fmt: skip
        views = {n: with_baseline(state, v) for n, v in views.items()}
        money = is_real_money(config)
        overfit = {
            n: found for n in views
            if (found := overfit_facts(state, n, views[n].sha256, real_money=money))
        }  # fmt: skip
        vetoed = operator_vetoes(state, views)
        busy = _backtest_busy(state)
        failed = failed_recently(state, views, now, config.autopilot.cooldown_hours)
    venue = trading_venue(config)
    facts = Facts(
        config=config.autopilot, mode=config.mode, real_money=is_real_money(config),
        venue=None if venue is None else venue[0],
        allowlist=tuple(config.risk.allowlist.get(venue[0], ())) if venue else (),
        strategies=views, actions_used=used.actions, backtests_used=used.backtests,
        last_change=store.last_changes(),
        evidence_ok={n: evidence_ok(d, views[n].sha256, now) for n, d in data.items()}, now=now,
        vetoed=vetoed, backtest_busy=busy, backtest_failed=failed,
        backtest_available=has_paper_venue(config), overfit=overfit,
        min_fee_bps=FALLBACK_FEE_BPS if min_fee_bps is None else min_fee_bps,
        min_slippage_bps=MIN_SLIPPAGE_BPS,
    )  # fmt: skip
    return Gathered(facts, data, store.recent(PREVIOUS, cycles_only=True))


def with_baseline(conn: sqlite3.Connection, view: StrategyView) -> StrategyView:
    """Jangkar tune (M1): versi operator terbaru, lalu baseline autopilot yang tersimpan."""
    row = conn.execute(_OPERATOR_VERSION, (view.name,)).fetchone()
    if row is not None:
        return replace(view, baseline=str(row[0]), baseline_from="operator")
    row = conn.execute("SELECT content FROM autopilot_baselines WHERE strategy = ?",
                       (view.name,)).fetchone()  # fmt: skip
    if row is not None:
        return replace(view, baseline=str(row[0]), baseline_from="autopilot")
    return view


def operator_vetoes(conn: sqlite3.Connection, views: Mapping[str, StrategyView]) -> frozenset[str]:
    """Strategi yang dihentikan operator (M4): aksi status terakhir = jeda/arsip oleh operator,
    atau berstatus `watch` tanpa jeda autopilot sebagai aksi status terakhir (CLI, tangan,
    kurator). Fail-closed: hanya jeda autopilot sendiri yang boleh dibatalkan autopilot."""
    last: dict[str, tuple[str, bool]] = {}
    for action, login, result in conn.execute(_STATUS_ACTS).fetchall():
        name = _load(result).get("strategy")
        if isinstance(name, str):
            last[name] = (str(action), login == "autopilot")
    vetoed: set[str] = set()
    for name, view in views.items():
        act = last.get(name)
        stopped = act is not None and not act[1] and act[0] in OPERATOR_STOPS
        if stopped or (view.spec.status == "watch" and act != ("strategy-pause", True)):
            vetoed.add(name)
    return frozenset(vetoed)


def _state(paths: ProfilePaths) -> sqlite3.Connection:
    return sqlite3.connect(f"{paths.state_db.resolve().as_uri()}?mode=ro", uri=True)
