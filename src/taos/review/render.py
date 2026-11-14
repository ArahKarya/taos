"""Tinjauan trade sebagai JSON (RPC + dashboard) dan teks Telegram berbahasa Indonesia.

Hanya kode dan angka: id trade, simbol, nama strategi, angka (string desimal, tanpa float), dan
kode alasan keluar. Tidak ada teks bebas dari jurnal (rasional, pesan agent) yang ikut keluar.
"""

import sqlite3
from decimal import Decimal
from typing import Any

from taos.review.stats import ReviewStats, summarize
from taos.review.trades import ClosedTrade, load_closed_trades

DEFAULT_LIMIT = 50
SHOWN_IN_TEXT = 10
_PLACES = Decimal("1e-8")
TELEGRAM_SAFE = 3500  # batas Telegram 4096; sisa ruang untuk awalan/akhiran
MAX_STRATEGY_LINES = 8
TRUNCATED = "... (dipotong; selengkapnya di dashboard)"
EMPTY_TEXT = "Belum ada trade tertutup di profil ini."
REASONS = {
    "stop": "stop",
    "take_profit": "take profit",
    "close_agent": "tutup agent",
    "close_operator": "tutup operator",
    "close_guardian": "tutup guardian",
    "unknown": "tak diketahui",
}


def num(value: Decimal | None) -> str | None:
    """Desimal sebagai teks polos (maks 8 desimal), tanpa notasi ilmiah."""
    if value is None:
        return None
    return format(value.quantize(_PLACES).normalize(), "f")


def review_json(conn: sqlite3.Connection, *, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
    trades = load_closed_trades(conn, limit=limit)
    stats = summarize(trades)
    return {
        "count": stats.count,
        "window": limit,
        "summary": _summary(stats),
        "by_strategy": [
            {
                "name": r.name,
                "count": r.count,
                "wins": r.wins,
                "win_rate_pct": num(r.win_rate_pct),
                "total_pnl": num(r.total_pnl),
                "expectancy": num(r.expectancy),
            }
            for r in stats.by_strategy
        ],
        "trades": [_trade(t) for t in trades],
    }


def _summary(s: ReviewStats) -> dict[str, Any]:
    return {
        "wins": s.wins,
        "losses": s.losses,
        "win_rate_pct": num(s.win_rate_pct),
        "total_pnl": num(s.total_pnl),
        "expectancy": num(s.expectancy),
        "profit_factor": num(s.profit_factor),
        "avg_win": num(s.avg_win),
        "avg_loss": num(s.avg_loss),
        "avg_r": num(s.avg_r),
        "avg_hold_s": None if s.avg_hold is None else int(s.avg_hold.total_seconds()),
        "worst": _extreme(s.worst),
        "best": _extreme(s.best),
        "max_win_streak": s.max_win_streak,
        "max_loss_streak": s.max_loss_streak,
        "current_streak": s.current_streak,
    }


def _extreme(t: ClosedTrade | None) -> dict[str, Any] | None:
    if t is None:
        return None
    return {"id": t.id, "symbol": t.symbol, "strategy": t.strategy, "pnl": num(t.pnl)}


def _trade(t: ClosedTrade) -> dict[str, Any]:
    return {
        "id": t.id,
        "symbol": t.symbol,
        "strategy": t.strategy,
        "side": t.side,
        "qty": num(t.qty),
        "entry_price": num(t.entry_price),
        "exit_price": num(t.exit_price),
        "stop": num(t.stop),
        "opened_at": t.opened_at.isoformat(),
        "closed_at": t.closed_at.isoformat(),
        "hold_s": int(t.hold.total_seconds()),
        "pnl": num(t.pnl),
        "r_multiple": num(t.r_multiple),
        "exit_reason": t.exit_reason,
    }


# --- teks Telegram --------------------------------------------------------------------------


def fit_text(text: str, limit: int = TELEGRAM_SAFE) -> str:
    """Potong di batas baris agar satu balasan muat di satu pesan Telegram."""
    if len(text) <= limit:
        return text
    room = limit - len(TRUNCATED) - 1
    head = text[:room]
    if "\n" in head:
        head = head[: head.rindex("\n")]
    return f"{head}\n{TRUNCATED}"


def hold_text(seconds: int) -> str:
    days, rest = divmod(max(seconds, 0), 86_400)
    hours, rest = divmod(rest, 3_600)
    minutes = rest // 60
    parts = [f"{days}h"] if days else []
    if hours:
        parts.append(f"{hours}j")
    if minutes or not parts:
        parts.append(f"{minutes}m")
    return " ".join(parts)


def _short(value: str | None, places: int = 4, *, sign: bool = True) -> str:
    """Angka teks untuk layar kecil: dibulatkan ke `places` desimal, tanda + untuk positif."""
    if value is None:
        return "-"
    rounded = Decimal(value).quantize(Decimal(1).scaleb(-places)).normalize()
    text = format(rounded, "f")
    return f"+{text}" if sign and rounded > 0 else text


def _streak(n: int) -> str:
    return f"menang {n}" if n > 0 else f"kalah {-n}" if n < 0 else "-"


def review_text(data: dict[str, Any]) -> str:
    if data["count"] == 0:
        return EMPTY_TEXT
    s = data["summary"]
    lines = [
        f"Tinjauan trade: {data['count']} terakhir",
        f"menang {s['wins']} / kalah {s['losses']}"
        f" | win rate {_short(s['win_rate_pct'], 1, sign=False)}%",
        f"total PnL {_short(s['total_pnl'])} | expectancy {_short(s['expectancy'])}"
        f" | profit factor {_short(s['profit_factor'], 2, sign=False)}",
        f"rata-rata menang {_short(s['avg_win'])} | kalah {_short(s['avg_loss'])}"
        f" | R rata-rata {_short(s['avg_r'], 2)}",
    ]
    worst = s["worst"]
    if worst is not None:
        lines.append(
            f"terburuk {worst['symbol']} {_short(worst['pnl'])} ({worst['strategy'] or '-'})"
        )
    lines.append(
        f"streak: menang maks {s['max_win_streak']}, kalah maks {s['max_loss_streak']},"
        f" kini {_streak(s['current_streak'])}"
    )
    if s["avg_hold_s"] is not None:
        lines.append(f"tahan rata-rata {hold_text(s['avg_hold_s'])}")
    lines.append("Per strategi:")
    shown = data["by_strategy"][:MAX_STRATEGY_LINES]
    lines.extend(
        f"- {r['name']}: {r['count']} trade | win {_short(r['win_rate_pct'], 0, sign=False)}%"
        f" | PnL {_short(r['total_pnl'])}"
        for r in shown
    )
    if len(data["by_strategy"]) > len(shown):
        lines.append(f"- ... {len(data['by_strategy']) - len(shown)} strategi lain")
    lines.append(f"Trade terakhir ({min(SHOWN_IN_TEXT, data['count'])}):")
    lines.extend(_trade_line(t) for t in data["trades"][:SHOWN_IN_TEXT])
    return fit_text("\n".join(lines))


def _trade_line(t: dict[str, Any]) -> str:
    r = "" if t["r_multiple"] is None else f" {_short(t['r_multiple'], 1)}R"
    return (
        f"- {t['side']} {t['symbol']} {t['strategy'] or '-'} {_short(t['entry_price'], sign=False)}"
        f"->{_short(t['exit_price'], sign=False)} PnL {_short(t['pnl'])}{r}"
        f" | {hold_text(t['hold_s'])} | {REASONS.get(t['exit_reason'], t['exit_reason'])}"
    )
