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
import logging
import os
import shutil
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.config.share import keep_mode
from taos.journal import db
from taos.journal.db import transaction
from taos.journal.decimal_codec import from_db
from taos.skills.activation import record_review, with_status
from taos.skills.loader import Strategy, load_strategies

Verdict = Literal["good", "bad", "insufficient"]
StatusChange = Callable[[str, str], None]
_log = logging.getLogger("taos.skills")
MIN_INTERVAL = timedelta(days=6)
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

    def run(self, now: datetime, on_change: StatusChange | None = None) -> CurationResult:
        """Nilai semua strategi, terapkan perubahan status, kembalikan laporan untuk operator.

        Satu strategi yang gagal tidak menghentikan yang lain, dan `on_change` dipanggil tepat
        setelah tiap file berubah agar runner tidak pernah tertinggal dari disk (review #98, M4).
        """
        strategies = [
            s for s in load_strategies(self._paths.skills).strategies
            if s.spec.status in {"active", "watch"}
        ]  # fmt: skip
        lines = [f"🧹 Strategy curator ({now.date().isoformat()})"]
        changes: list[tuple[str, str]] = []
        state = {"backup": False}
        for strategy in strategies:
            try:
                line = self._curate(strategy, now, state, changes, on_change)
            except Exception as exc:  # satu file rusak/terkunci tidak menghentikan kurasi lain
                _log.exception("curating %s failed", strategy.spec.name)
                line = f"{strategy.spec.name}: not evaluated ({type(exc).__name__})"
            lines.append(line)
        if not strategies:
            lines.append("no active or watched strategies")
        return CurationResult("\n".join(lines), tuple(changes))

    def _curate(
        self,
        strategy: Strategy,
        now: datetime,
        state: dict[str, bool],
        changes: list[tuple[str, str]],
        on_change: StatusChange | None,
    ) -> str:
        name, before = strategy.spec.name, strategy.spec.status
        if strategy.spec.pinned:
            return f"{name}: pinned, skipped"
        last = self._last(name)
        if last is not None and now - last[0] < MIN_INTERVAL:
            # Jalan manual/catch-up tidak boleh mempercepat watch→archived (review #98, M3).
            return f"{name}: evaluated {last[0].date().isoformat()}, skipped until next week"
        evaluation = self._evaluate(name, now, since_last=last[0] if last else None,
                                    watch=before == "watch")  # fmt: skip
        previous = last[1] if last is not None and last[2] == "watch" else None
        after = decide(before, evaluation.verdict, previous)
        if after == "archived" and self._holding(name):
            # Posisi terbuka tetap dikelola (exit) sampai flat; arsip menunggu (review #98, M1).
            after, evaluation = (
                before,
                replace(
                    evaluation,
                    reason=f"{evaluation.reason}; open position, archive after it closes",
                ),
            )
        if after != before:
            if not state["backup"]:
                self._backup(now)
                state["backup"] = True
            self._apply(strategy, after)
            changes.append((name, after))
            if on_change is not None:
                on_change(name, after)
        self._record(evaluation, before, after, now)
        return _line(evaluation, before, after)

    def run_report(self, now: datetime) -> str:
        return self.run(now).report

    # --- metrik -----------------------------------------------------------------------------

    def _evaluate(
        self, name: str, now: datetime, *, since_last: datetime | None = None, watch: bool = False
    ) -> Evaluation:
        with closing(db.connect(self._paths.trades_db)) as conn:
            pnls, first = _closed_trades(conn, name)
            llm = _llm_cost(conn, name)
            # Watch tanpa evaluasi sebelumnya (mis. diset operator): belum ada bukti "baru".
            fresh = _closed_since(conn, name, since_last) if since_last else (0 if watch else 1)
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
        if watch and verdict == "good" and fresh == 0:
            # Strategi watch tidak membuka posisi: tanpa trade baru, "bagus lagi" hanyalah data
            # yang sama dihitung dua kali (review #98, M2). Win rate hanya informasi.
            return Evaluation(name, "insufficient", len(pnls), expectancy, win_rate, drawdown,
                              "no new closed trades since the last evaluation")  # fmt: skip
        return Evaluation(name, verdict, len(pnls), expectancy, win_rate, drawdown, reason)

    # --- state ------------------------------------------------------------------------------

    def _last(self, name: str) -> tuple[datetime, Verdict, str] | None:
        """Evaluasi terakhir: waktu, verdict, dan status sesudahnya."""
        with closing(db.open_database(self._paths.state_db, "state")) as conn:
            row = conn.execute(
                "SELECT evaluated_at, verdict, status_after FROM strategy_curation"
                " WHERE name = ? ORDER BY id DESC LIMIT 1",
                (name,),
            ).fetchone()
        return (datetime.fromisoformat(row[0]), row[1], str(row[2])) if row else None

    def _holding(self, name: str) -> bool:
        with closing(db.connect(self._paths.trades_db)) as conn:
            rows = conn.execute(
                "SELECT p.qty FROM positions p JOIN strategies s ON s.id = p.strategy_id"
                " WHERE s.name = ?",
                (name,),
            ).fetchall()
        return any(from_db(r[0]) != 0 for r in rows)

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
        raw = strategy.path.read_bytes()  # satu kali baca: cek tinjauan dan isi dari byte sama
        was_reviewed = _review_matches(self._paths.state_db, strategy.spec.name, raw)
        text = with_status(raw.decode("utf-8"), status)
        tmp = strategy.path.with_name(f".{strategy.path.name}.curator.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, strategy.path)  # atomik (review #98, M5)
        keep_mode(strategy.path, strategy.path.parent)  # tetap terbaca dashboard (U3, B60)
        if strategy.spec.created_by == "agent" and was_reviewed:
            # Kurator kode tepercaya: perubahan statusnya tidak membatalkan tinjauan operator.
            record_review(
                self._paths.state_db, strategy.spec.name,
                hashlib.sha256(text.encode("utf-8")).hexdigest(),
            )  # fmt: skip


def _review_matches(state_db: Path, name: str, raw: bytes) -> bool:
    with closing(db.open_database(state_db, "state")) as conn:
        row = conn.execute("SELECT sha256 FROM skill_reviews WHERE name = ?", (name,)).fetchone()
    return row is not None and row[0] == hashlib.sha256(raw).hexdigest()


def _closed_since(conn: sqlite3.Connection, name: str, since: datetime) -> int:
    return int(conn.execute(
        "SELECT COUNT(*) FROM trades t JOIN strategies s ON s.id = t.strategy_id"
        " WHERE s.name = ? AND t.closed_at IS NOT NULL AND t.closed_at > ?",
        (name, since.isoformat()),
    ).fetchone()[0])  # fmt: skip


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
