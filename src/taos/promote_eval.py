"""Evaluasi per strategi untuk `taos profile promote` (FR-EVAL-04, B4).

Metrik FR-EVAL-02 dihitung oleh `taos.report.build_report` (tanpa salinan rumus) per strategi yang
aktif di periode evaluasi, di samping dua baseline (FR-EVAL-01):
- buy & hold aset dan periode yang sama (data pasar, dari baseline `taos report`);
- versi `script` strategi yang sama yang BERJALAN BERDAMPINGAN. Journal tidak mencatat mode
  keputusan, jadi run berdampingan hanya dikenali dari profil lain (`--script-profile`) yang
  menjalankan strategi bernama sama dengan `decision_mode: script` dan punya jejaknya di journal.
  Tanpa itu baseline ditulis "no script baseline recorded"; backtest versi script dari `taos
  report` hanya ditampilkan sebagai perkiraan dan tidak dipakai untuk peringatan.

Q1 (B64): tiap strategi juga membawa signifikansi live (edge vs entry acak, jendela `all` 180
hari dan `recent` 30 trade). Peringatan "mirip acak" memakai jendela `all`: promosi menilai
seluruh rekam jejak, sampelnya terbesar, dan `recent` sudah dipakai untuk saran jeda di tampilan
strategi (§3.4). Jendelanya bawaan Q1 (180 hari), bukan periode metrik FR-EVAL-02: periode shadow
7 hari hampir tidak pernah mencapai 20 episode sehingga peringatannya tidak akan pernah muncul.

Peringatan hanya peringatan: syarat naik mode di `promote.py` tidak berubah (PRD FR-EVAL-04).
"""

import sqlite3
import threading
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal

from taos.backtest.command import BacktestSource
from taos.config.profile import ProfileError, profile_paths
from taos.eval import journal as ej
from taos.eval import live_significance as ls
from taos.eval.live_significance import LiveSignificance
from taos.eval.metrics import Metrics
from taos.eval.significance import MIN_EPISODES
from taos.eval.significance_cache import ResultCache
from taos.report import (
    Report,
    ReportError,
    ReportRequest,
    build_report,
    edge_lines,
    fmt_num,
    fmt_pct,
)
from taos.skills.loader import load_strategies

LLM_MODES = frozenset({"llm_filter", "llm_full"})
NO_SCRIPT = "no script baseline recorded"


@dataclass(frozen=True)
class EvalRequest:
    profile: str
    since: datetime
    until: datetime
    script_profile: str | None = None
    baselines: bool = True


@dataclass(frozen=True)
class StrategyEval:
    name: str
    decision_mode: str | None  # None: SKILL.md strategi ini tidak ada lagi di profil
    report: Report
    script: Metrics | None  # run script berdampingan yang tercatat, bila ada
    script_note: str
    warning: str | None  # baseline script (FR-EVAL-04)
    significance: LiveSignificance | None = None  # Q1: None = tidak bisa dihitung
    significance_warning: str | None = None

    @property
    def warnings(self) -> tuple[str, ...]:
        return tuple(w for w in (self.warning, self.significance_warning) if w)


@dataclass(frozen=True)
class Evaluation:
    profile: str
    since: datetime
    until: datetime
    strategies: tuple[StrategyEval, ...]
    notes: tuple[str, ...] = ()
    baselines: bool = True


def empty_evaluation(profile: str, until: datetime, note: str) -> Evaluation:
    return Evaluation(profile, until, until, (), (note,))


def evaluate(request: EvalRequest, *, source: BacktestSource | None = None) -> Evaluation:
    paths = profile_paths(request.profile)
    conn = sqlite3.connect(f"{paths.trades_db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        names = ej.active_strategies(conn, since=request.since)
    finally:
        conn.close()
    modes = _decision_modes(request.profile)
    lines: list[StrategyEval] = []
    notes: list[str] = []
    for name in names:
        try:
            lines.append(_one(request, name, modes.get(name), source))
        except ReportError as exc:
            notes.append(f"{name}: {exc}")
    if not names:
        notes.append("no strategy activity in the evaluation period")
    return Evaluation(request.profile, request.since, request.until, tuple(lines), tuple(notes),
                      request.baselines)  # fmt: skip


def _one(
    request: EvalRequest, name: str, mode: str | None, source: BacktestSource | None
) -> StrategyEval:
    report = build_report(
        ReportRequest(request.profile, strategy=name, since=request.since,
                      baselines=request.baselines, significance=False),
        source=source, now=request.until,
    )  # fmt: skip
    live, note = _significance(request, name)
    if note is not None:
        report = replace(report, notes=(*report.notes, note))
    edge = _significance_warning(name, live)
    if mode == "script":
        return StrategyEval(name, mode, report, report.metrics, "the strategy is its own script"
                            " version (decision_mode: script)", None, live, edge)  # fmt: skip
    script, note = _recorded_script(request, name)
    warning = _warning(name, mode, report, script)
    return StrategyEval(name, mode, report, script, note, warning, live, edge)


# Review H1: `ui.promotion` dan aksi promosi menilai di proses daemon; Monte Carlo tiap strategi
# tidak boleh diulang di setiap bacaan checklist. Satu perhitungan sekaligus, hasil di-LRU.
SIGNIFICANCE_CACHE_MAX = 64
_cache: ResultCache[ls.CacheKey, LiveSignificance] = ResultCache(SIGNIFICANCE_CACHE_MAX)
_compute_lock = threading.Lock()


def clear_significance_cache() -> None:
    _cache.clear()


def _significance(request: EvalRequest, name: str) -> tuple[LiveSignificance | None, str | None]:
    try:
        return _cached_significance(request.profile, name, request.until), None
    except Exception as exc:  # review M5: Q1 hanya ukuran, tak boleh mematahkan promosi
        return None, f"edge vs random unavailable: {type(exc).__name__}: {exc}"


def _cached_significance(profile: str, name: str, now: datetime) -> LiveSignificance:
    key = ls.cache_key(profile, name, now=now)
    found = _cache.get(key)
    if found is not None:
        return found
    with _compute_lock:  # permintaan serentak menunggu lalu memakai hasil yang sama
        found = _cache.get(key)
        if found is None:
            found = ls.evaluate(profile, name, now=now)
            _cache.put(key, found, complete=found.complete)
    return found


def _significance_warning(name: str, live: LiveSignificance | None) -> str | None:
    found = live.all if live is not None else None
    if found is None or found.status != "random_like" or found.episodes < MIN_EPISODES:
        return None
    p_adjusted = found.to_dict()["p_adjusted"]
    return (
        f"{name}: results so far are indistinguishable from random entries (p_adj={p_adjusted});"
        " consider more paper time before promoting."
    )


def _recorded_script(request: EvalRequest, name: str) -> tuple[Metrics | None, str]:
    other = request.script_profile
    if other is None:
        return None, f"{NO_SCRIPT} (pass --script-profile <profile running it in script mode>)"
    mode = _decision_modes(other).get(name)
    if mode != "script":
        found = "has no such strategy" if mode is None else f"runs it as {mode}"
        return None, f"{NO_SCRIPT} ({other} {found})"
    try:
        report = build_report(
            ReportRequest(other, strategy=name, since=request.since, baselines=False),
            source=None, now=request.until,
        )  # fmt: skip
    except ReportError as exc:
        return None, f"{NO_SCRIPT} ({other}: {exc})"
    if not _ran(other, name, request.since):
        return None, f"{NO_SCRIPT} ({other} has no journal activity for it in the period)"
    return report.metrics, f"recorded side-by-side run in profile {other}"


def _ran(profile: str, name: str, since: datetime) -> bool:
    path = profile_paths(profile).trades_db
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return name in ej.active_strategies(conn, since=since)
    finally:
        conn.close()


def _decision_modes(profile: str) -> dict[str, str]:
    try:
        skills = profile_paths(profile).skills
    except ProfileError:
        return {}
    return {s.spec.name: s.spec.decision_mode for s in load_strategies(skills).strategies}


def _warning(name: str, mode: str | None, report: Report, script: Metrics | None) -> str | None:
    if mode not in LLM_MODES:
        return None
    if script is None:
        return (
            f"{name} ({mode}): cannot confirm it beats its script version after fees and LLM"
            f" cost: {NO_SCRIPT}."
        )
    ours, theirs = report.metrics.net_return_pct, script.net_return_pct
    if ours > theirs:
        return None
    return (
        f"{name} ({mode}) does not beat its script version after fees and LLM cost"
        f" ({fmt_pct(ours)} vs {fmt_pct(theirs)})."
    )


# --- tampilan --------------------------------------------------------------------------------

_ROWS: tuple[tuple[str, str], ...] = (
    ("net return (after fees + LLM)", "net_return_pct"),
    ("max drawdown", "max_drawdown_pct"),
    ("Sharpe", "sharpe"),
    ("expectancy", "expectancy"),
    ("win rate", "win_rate_pct"),
    ("trades", "trades"),
    ("LLM cost USD", "llm_cost"),
    ("LLM cost per trade", "llm_cost_per_trade"),
)
_PCT = frozenset({"net_return_pct", "max_drawdown_pct", "win_rate_pct"})


def render_evaluation(evaluation: Evaluation) -> list[str]:
    period = f"{_when(evaluation.since)} -> {_when(evaluation.until)}"
    lines = [f"Evaluation {evaluation.profile} · {period} (FR-EVAL-02):"]
    for line in evaluation.strategies:
        lines.extend(_render_strategy(line, baselines=evaluation.baselines))
    lines.extend(f"  Note: {note}" for note in evaluation.notes)
    warnings = [text for line in evaluation.strategies for text in line.warnings]
    lines.extend(f"WARNING: {text} Promotion rules are unchanged." for text in warnings)
    return lines


def _render_strategy(line: StrategyEval, *, baselines: bool) -> list[str]:
    mode = line.decision_mode or "decision mode unknown: SKILL.md not found"
    script_head = "script version" if line.script is not None else NO_SCRIPT
    lines = [
        f"  {line.name} ({mode})",
        f"    {'metric':<30} {'strategy':>12}  {script_head}",
    ]
    for label, attr in _ROWS:
        ours = _cell(line.report.metrics, attr)
        theirs = _cell(line.script, attr) if line.script is not None else "-"
        lines.append(f"    {label:<30} {ours:>12}  {theirs}")
    report = line.report
    held = fmt_pct(report.buy_and_hold_pct) if baselines else "not computed (--no-baselines)"
    lines.append(f"    buy & hold (same symbols and period): {held}")
    lines.append(f"    script baseline: {line.script_note}")
    if report.script_return_pct is not None:
        lines.append(
            f"    script backtest of the same period: {fmt_pct(report.script_return_pct)}"
            " (approximation, not a side-by-side run; not used for the warning)"
        )
    window = f"{ls.WINDOW_DAYS} days"
    lines.extend(f"    {text}" for text in edge_lines(line.name, line.significance, window))
    lines.extend(f"    note: {note}" for note in report.notes)
    return lines


def _cell(metrics: Metrics | None, attr: str) -> str:
    value: object = getattr(metrics, attr)
    if isinstance(value, int):
        return str(value)
    decimal = value if isinstance(value, Decimal) else None
    return fmt_pct(decimal) if attr in _PCT else fmt_num(decimal)


def _when(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M")
