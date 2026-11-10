"""Kurator strategi mingguan (F5-4, FR-SKL-04, B28).

Kode deterministik, tanpa LLM. Kurator menilai strategi `active`/`watch` dari trade selesai di
journal dan menggeser statusnya:

- `active → watch` bila buruk;
- `watch → archived` bila masih buruk di evaluasi berikutnya;
- `watch → active` bila bagus dua kali berturut-turut.

Kurator tidak menyentuh `draft` (wewenang operator), tidak menghidupkan `archived`, tidak pernah
menghapus, dan melewati strategi `pinned`. Folder skill di-backup sebelum perubahan pertama.
"""

import hashlib
import shutil
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.journal import db
from taos.journal.db import transaction
from taos.journal.decimal_codec import from_db
from taos.skills.activation import record_review, reviewed, with_status
from taos.skills.loader import Strategy, load_strategies

Verdict = Literal["good", "bad", "insufficient"]
MIN_DAYS = 30
MIN_TRADES = 20
RECENT_TRADES = 50  # metrik dari 50 trade terakhir: strategi dinilai dari perilakunya sekarang
MAX_DRAWDOWN_PCT = Decimal(10)
_ZERO = Decimal(0)
_HUNDRED = Decimal(100)


@dataclass(frozen=True)
class Evaluation:
    name: str
    verdict: Verdict
    trades: int
    expectancy: Decimal | None
    win_rate_pct: Decimal | None
    drawdown_pct: Decimal | None
    reason: str


def decide(status: str, verdict: Verdict, previous: Verdict | None) -> str:
    if verdict == "insufficient" or status not in {"active", "watch"}:
        return status
    if status == "active":
        return "watch" if verdict == "bad" else "active"
    if verdict == "bad":
        return "archived"
    return "active" if previous == "good" else "watch"


@dataclass(frozen=True)
class CurationResult:
    report: str
    changes: tuple[tuple[str, str], ...]  # (nama, status baru)


class Curator:
    def __init__(self, paths: ProfilePaths, config: TaosConfig) -> None:
        self._paths = paths
        self._config = config

    def run(self, now: datetime) -> CurationResult:
        """Nilai semua strategi, terapkan perubahan status, kembalikan laporan untuk operator."""
        strategies = [
            s for s in load_strategies(self._paths.skills).strategies
            if s.spec.status in {"active", "watch"}
        ]  # fmt: skip
        lines = [f"🧹 Strategy curator ({now.date().isoformat()})"]
        changes: list[tuple[str, str]] = []
        backup_done = False
        for strategy in strategies:
            if strategy.spec.pinned:
                lines.append(f"{strategy.spec.name}: pinned, skipped")
                continue
            evaluation = self._evaluate(strategy.spec.name, now)
            before = strategy.spec.status
            after = decide(before, evaluation.verdict, self._previous(strategy.spec.name))
            if after != before:
                if not backup_done:
                    self._backup(now)
                    backup_done = True
                self._apply(strategy, after)
                changes.append((strategy.spec.name, after))
            self._record(evaluation, before, after, now)
            lines.append(_line(evaluation, before, after))
        if not strategies:
            lines.append("no active or watched strategies")
        return CurationResult("\n".join(lines), tuple(changes))

    def run_report(self, now: datetime) -> str:
        return self.run(now).report

    # --- metrik -----------------------------------------------------------------------------

    def _evaluate(self, name: str, now: datetime) -> Evaluation:
        with closing(db.connect(self._paths.trades_db)) as conn:
            pnls, first = _closed_trades(conn, name)
            llm = _llm_cost(conn, name)
        if first is None or now - first < timedelta(days=MIN_DAYS) or len(pnls) < MIN_TRADES:
            return Evaluation(name, "insufficient", len(pnls), None, None, None,
                              f"not enough history ({len(pnls)} trades)")  # fmt: skip
        recent = pnls[-RECENT_TRADES:]
        share = llm * Decimal(len(recent)) / Decimal(len(pnls))  # biaya LLM periode yang sama
        expectancy = (sum(recent, _ZERO) - share) / Decimal(len(recent))
        win_rate = Decimal(sum(1 for p in recent if p > 0)) / Decimal(len(recent)) * _HUNDRED
        drawdown = _drawdown_pct(recent, self._config.equity_allocation)
        bad = [
            *([f"expectancy {_q(expectancy)}"] if expectancy < 0 else []),
            *([f"drawdown {_q(drawdown)}%"] if drawdown > MAX_DRAWDOWN_PCT else []),
        ]
        verdict: Verdict = "bad" if bad else "good"
        reason = ", ".join(bad) or f"expectancy {_q(expectancy)}, drawdown {_q(drawdown)}%"
        return Evaluation(name, verdict, len(pnls), expectancy, win_rate, drawdown, reason)

    # --- state ------------------------------------------------------------------------------

    def _previous(self, name: str) -> Verdict | None:
        with closing(db.open_database(self._paths.state_db, "state")) as conn:
            row = conn.execute(
                "SELECT verdict FROM strategy_curation WHERE name = ? ORDER BY id DESC LIMIT 1",
                (name,),
            ).fetchone()
        return row[0] if row else None

    def _record(self, evaluation: Evaluation, before: str, after: str, now: datetime) -> None:
        with closing(db.open_database(self._paths.state_db, "state")) as conn, transaction(conn):
            conn.execute(
                "INSERT INTO strategy_curation (name, evaluated_at, verdict, status_before,"
                " status_after, detail) VALUES (?, ?, ?, ?, ?, ?)",
                (evaluation.name, now.isoformat(), evaluation.verdict, before, after,
                 evaluation.reason[:300]),
            )  # fmt: skip

    def _backup(self, now: datetime) -> None:
        target = self._paths.skills / ".backup" / now.strftime("%Y%m%dT%H%M%SZ")
        for skill in self._paths.skills.glob("*/SKILL.md"):
            if skill.parent.name.startswith("."):
                continue
            destination = target / skill.parent.name / "SKILL.md"
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(skill, destination)

    def _apply(self, strategy: Strategy, status: str) -> None:
        was_reviewed = reviewed(self._paths.state_db, strategy)
        text = with_status(strategy.path.read_text(encoding="utf-8"), status)
        strategy.path.write_text(text, encoding="utf-8")
        if strategy.spec.created_by == "agent" and was_reviewed:
            # Kurator kode tepercaya: perubahan statusnya tidak membatalkan tinjauan operator.
            record_review(
                self._paths.state_db, strategy.spec.name,
                hashlib.sha256(text.encode("utf-8")).hexdigest(),
            )  # fmt: skip


def _closed_trades(conn: sqlite3.Connection, name: str) -> tuple[list[Decimal], datetime | None]:
    rows = conn.execute(
        "SELECT t.realized_pnl, t.opened_at FROM trades t JOIN strategies s ON s.id = t.strategy_id"
        " WHERE s.name = ? AND t.closed_at IS NOT NULL ORDER BY t.closed_at, t.rowid",
        (name,),
    ).fetchall()
    first = conn.execute(
        "SELECT MIN(t.opened_at) FROM trades t JOIN strategies s ON s.id = t.strategy_id"
        " WHERE s.name = ?",
        (name,),
    ).fetchone()[0]
    return [from_db(r[0]) for r in rows], datetime.fromisoformat(first) if first else None


def _llm_cost(conn: sqlite3.Connection, name: str) -> Decimal:
    rows = conn.execute(
        "SELECT c.cost_usd FROM llm_costs c JOIN strategies s ON s.id = c.strategy_id"
        " WHERE s.name = ?",
        (name,),
    ).fetchall()
    return sum((from_db(r[0]) for r in rows), _ZERO)


def _drawdown_pct(pnls: list[Decimal], equity: Decimal) -> Decimal:
    """Penurunan terbesar kurva PnL kumulatif, dalam persen modal yang dialokasikan."""
    peak = cumulative = worst = _ZERO
    for pnl in pnls:
        cumulative += pnl
        peak = max(peak, cumulative)
        worst = max(worst, peak - cumulative)
    return worst / equity * _HUNDRED if equity > 0 else _ZERO


def _line(evaluation: Evaluation, before: str, after: str) -> str:
    change = f"{before} → {after}" if after != before else f"stays {before}"
    return f"{evaluation.name}: {change} ({evaluation.reason}; {evaluation.trades} trades)"


def _q(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01")).normalize(), "f")


__all__ = ["CurationResult", "Curator", "Evaluation", "decide"]
