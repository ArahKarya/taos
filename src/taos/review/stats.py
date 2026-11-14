"""Agregat tinjauan trade: win rate, expectancy, profit factor, streak, rincian per strategi.

Fungsi murni atas `ClosedTrade`; semua uang `Decimal`. Data kosong menghasilkan ringkasan nol
(nilai yang tak terdefinisi = None), bukan error.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from taos.review.trades import ClosedTrade

_ZERO = Decimal(0)
_HUNDRED = Decimal(100)
NO_STRATEGY = "-"


@dataclass(frozen=True)
class StrategyRow:
    name: str
    count: int
    wins: int
    win_rate_pct: Decimal
    total_pnl: Decimal
    expectancy: Decimal


@dataclass(frozen=True)
class ReviewStats:
    count: int
    wins: int
    losses: int
    win_rate_pct: Decimal | None
    total_pnl: Decimal
    expectancy: Decimal | None
    profit_factor: Decimal | None
    avg_win: Decimal | None
    avg_loss: Decimal | None
    avg_r: Decimal | None
    avg_hold: timedelta | None
    worst: ClosedTrade | None
    best: ClosedTrade | None
    max_win_streak: int
    max_loss_streak: int
    current_streak: int
    by_strategy: tuple[StrategyRow, ...]


def summarize(newest_first: Sequence[ClosedTrade]) -> ReviewStats:
    ordered = sorted(newest_first, key=lambda t: t.closed_at)
    wins = [t for t in ordered if t.pnl > 0]
    losses = [t for t in ordered if t.pnl < 0]
    n = len(ordered)
    gross_win = sum((t.pnl for t in wins), _ZERO)
    gross_loss = -sum((t.pnl for t in losses), _ZERO)
    total = sum((t.pnl for t in ordered), _ZERO)
    rs = [t.r_multiple for t in ordered if t.r_multiple is not None]
    max_w, max_l, current = _streaks(ordered)
    return ReviewStats(
        count=n,
        wins=len(wins),
        losses=len(losses),
        win_rate_pct=len(wins) * _HUNDRED / n if n else None,
        total_pnl=total,
        expectancy=total / n if n else None,
        profit_factor=gross_win / gross_loss if gross_loss > 0 else None,
        avg_win=gross_win / len(wins) if wins else None,
        avg_loss=-gross_loss / len(losses) if losses else None,
        avg_r=sum(rs, _ZERO) / len(rs) if rs else None,
        avg_hold=sum((t.hold for t in ordered), timedelta()) / n if n else None,
        worst=min(ordered, key=lambda t: t.pnl) if ordered else None,
        best=max(ordered, key=lambda t: t.pnl) if ordered else None,
        max_win_streak=max_w,
        max_loss_streak=max_l,
        current_streak=current,
        by_strategy=_by_strategy(ordered),
    )


def _streaks(ordered: Sequence[ClosedTrade]) -> tuple[int, int, int]:
    """(win beruntun terpanjang, loss beruntun terpanjang, streak berjalan: + menang, - kalah)."""
    best_w = best_l = run = 0
    for t in ordered:
        if t.pnl > 0:
            run = run + 1 if run > 0 else 1
        elif t.pnl < 0:
            run = run - 1 if run < 0 else -1
        else:
            run = 0
        best_w, best_l = max(best_w, run), max(best_l, -run)
    return best_w, best_l, run


def _by_strategy(ordered: Sequence[ClosedTrade]) -> tuple[StrategyRow, ...]:
    groups: dict[str, list[ClosedTrade]] = {}
    for t in ordered:
        groups.setdefault(t.strategy or NO_STRATEGY, []).append(t)
    rows = [_row(name, items) for name, items in groups.items()]
    return tuple(sorted(rows, key=lambda r: (-r.total_pnl, r.name)))


def _row(name: str, items: list[ClosedTrade]) -> StrategyRow:
    wins = sum(1 for t in items if t.pnl > 0)
    total = sum((t.pnl for t in items), _ZERO)
    return StrategyRow(
        name=name,
        count=len(items),
        wins=wins,
        win_rate_pct=wins * _HUNDRED / len(items),
        total_pnl=total,
        expectancy=total / len(items),
    )
