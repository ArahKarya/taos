"""Perbandingan shadow vs paper (F3-2, PRD 9): sinyal dan keputusan Risk Engine per candle.

Kunci sinyal adalah idempotency key strategi tanpa nama venue (`nama:simbol:tf:candle`), sehingga
candle yang sama di profil paper dan shadow bisa dipasangkan. Yang dibandingkan adalah keputusan
(disetujui/ditolak dan alasannya), bukan fill: shadow memang tidak pernah mengirim order.
"""

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

SignalKey = tuple[str, str, str, str]  # strategi, simbol, timeframe, candle


@dataclass(frozen=True)
class SignalDecision:
    direction: str
    decision: str  # approved, rejected, atau none (sinyal tanpa intent)
    failed_check: str | None


@dataclass(frozen=True)
class Comparison:
    matched: int
    agree: int
    disagreements: tuple[tuple[SignalKey, SignalDecision, SignalDecision], ...]
    only_a: tuple[SignalKey, ...]
    only_b: tuple[SignalKey, ...]

    @property
    def agreement_pct(self) -> Decimal | None:
        return None if self.matched == 0 else Decimal(self.agree) / self.matched * 100


_QUERY = (
    "SELECT s.idempotency_key, s.direction, d.decision, d.failed_check FROM signals s"
    " LEFT JOIN order_intents i ON i.signal_id = s.id"
    " LEFT JOIN risk_decisions d ON d.intent_id = i.id"
    " WHERE s.created_at >= ? ORDER BY s.created_at, i.created_at"
)


def signal_decisions(
    conn: sqlite3.Connection, *, since: datetime
) -> dict[SignalKey, SignalDecision]:
    decisions: dict[SignalKey, SignalDecision] = {}
    for key, direction, decision, failed in conn.execute(_QUERY, (since.isoformat(),)).fetchall():
        parts = str(key).split(":", 4)
        if len(parts) != 5:
            continue
        name, _venue, symbol, timeframe, candle = parts
        signal_key = (name, symbol, timeframe, candle)
        # Keputusan pertama per sinyal (entry atau penutupan) yang dibandingkan.
        decisions.setdefault(
            signal_key, SignalDecision(str(direction), str(decision or "none"), failed)
        )
    return decisions


def compare(a: dict[SignalKey, SignalDecision], b: dict[SignalKey, SignalDecision]) -> Comparison:
    shared = sorted(set(a) & set(b))
    disagreements = tuple(
        (key, a[key], b[key])
        for key in shared
        if (a[key].direction, a[key].decision) != (b[key].direction, b[key].decision)
    )
    return Comparison(
        matched=len(shared),
        agree=len(shared) - len(disagreements),
        disagreements=disagreements,
        only_a=tuple(sorted(set(a) - set(b))),
        only_b=tuple(sorted(set(b) - set(a))),
    )


def render_comparison(comparison: Comparison, a: str, b: str, *, limit: int = 10) -> list[str]:
    pct = comparison.agreement_pct
    lines = [
        f"Compare {a} vs {b}: {comparison.agree}/{comparison.matched} shared signals agree"
        + (f" ({pct:.1f}%)" if pct is not None else ""),
        f"Only in {a}: {len(comparison.only_a)} · only in {b}: {len(comparison.only_b)}",
    ]
    for key, left, right in comparison.disagreements[:limit]:
        name, symbol, timeframe, candle = key
        lines.append(
            f"  {name} {symbol} {timeframe} {candle}: {a} {left.direction}/{left.decision}"
            f"{' ' + left.failed_check if left.failed_check else ''} vs {b} {right.direction}/"
            f"{right.decision}{' ' + right.failed_check if right.failed_check else ''}"
        )
    return lines
