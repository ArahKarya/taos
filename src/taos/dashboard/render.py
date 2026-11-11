"""HTML dan JSON dashboard. Setiap teks dari journal/venue/LLM di-escape lewat `_e`.

Tanpa JavaScript: auto-refresh memakai `<meta http-equiv="refresh">`, sehingga CSP bisa
melarang semua script.
"""

import dataclasses
import json
from collections.abc import Sequence
from datetime import datetime
from html import escape

from taos.dashboard import fmt
from taos.dashboard.views import BoardView, KillView, ProfileView

_STYLE = """
body{font:14px/1.4 system-ui,sans-serif;margin:16px;background:#111;color:#ddd}
h1{font-size:18px}h2{font-size:16px;margin:24px 0 4px}h3{font-size:14px;margin:12px 0 4px}
section.profile{border:1px solid #333;border-radius:6px;padding:8px 12px;margin-bottom:16px}
table{border-collapse:collapse;width:100%;margin-bottom:8px}
td,th{border-bottom:1px solid #2a2a2a;padding:2px 6px;text-align:left;vertical-align:top}
th{color:#999;font-weight:normal}.num{text-align:right;font-variant-numeric:tabular-nums}
.error{background:#4a1515;border:1px solid #a33;padding:8px;border-radius:4px}
.warn{color:#f0b040}.on{color:#ff6060;font-weight:bold}.ok{color:#60d060}
.muted{color:#888}ul{margin:4px 0;padding-left:20px}
.proposal{white-space:pre-wrap;border-left:3px solid #f0b040;padding:4px 8px;margin:4px 0}
"""


def _e(value: object) -> str:
    return escape(str(value), quote=True)


def render_page(views: Sequence[ProfileView], *, now: datetime, refresh_s: int) -> str:
    body = "".join(_profile(v) for v in views) or "<p>No profile.</p>"
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f'<meta http-equiv="refresh" content="{int(refresh_s)}">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>TAOS dashboard</title><style>{_STYLE}</style></head><body>"
        f'<h1>TAOS dashboard <span class="muted">read-only · {_e(fmt.wib(now.isoformat()))}'
        f" · refresh {int(refresh_s)} s</span></h1>{body}</body></html>"
    )


def _profile(view: ProfileView) -> str:
    head = f'<section class="profile"><h2>{_e(view.name)}</h2>'
    if view.error:
        box = f'<div class="error">Cannot read this profile: {_e(view.error)}</div>'
        return f"{head}{box}</section>"
    parts = (
        _overview(view),
        _warnings(view.warnings),
        _positions(view),
        _orders(view),
        _signals(view),
        _reconciliations(view),
        _strategies(view),
        _board(view.board),
        _notices(view.notices),
    )
    return head + "".join(parts) + "</section>"


def _overview(view: ProfileView) -> str:
    venues = ", ".join(
        f"{v.name} ({v.type}/{v.market}{'' if v.exchange == '-' else ' ' + v.exchange}"
        f"{' testnet' if v.testnet else ''})"
        for v in view.venues
    )
    daemon = f"running (pid {view.pid})" if view.pid is not None else "not running"
    rows = (
        ("Mode", view.mode),
        ("Venues", venues or "-"),
        ("Daemon", daemon),
        (f"Equity ({view.base_currency})", view.equity),
        ("PnL today (WIB)", view.pnl_today),
        ("Drawdown from peak %", view.drawdown_pct),
        ("LLM cost today / budget (USD)", f"{view.llm_cost_today} / {view.llm_budget}"),
    )
    cells = "".join(f"<tr><th>{_e(k)}</th><td>{_e(v)}</td></tr>" for k, v in rows)
    return f"<table>{cells}<tr><th>Kill switch</th><td>{_kill(view.kill)}</td></tr></table>"


def _kill(kill: KillView) -> str:
    if kill.global_mode is not None:
        return f'<span class="on">ON ({_e(kill.global_mode)}, all venues)</span>'
    if kill.venues:
        scoped = ", ".join(f"{_e(v)} ({_e(m)})" for v, m in kill.venues.items())
        return f'<span class="on">ON for {scoped}</span>'
    return '<span class="ok">off</span>'


def _warnings(warnings: Sequence[str]) -> str:
    return "".join(f'<p class="warn">{_e(w)}</p>' for w in warnings)


def _table(title: str, headers: Sequence[str], rows: Sequence[Sequence[object]]) -> str:
    if not rows:
        return f'<h3>{_e(title)}</h3><p class="muted">none</p>'
    head = "".join(f"<th>{_e(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{_e(c)}</td>" for c in row) + "</tr>" for row in rows)
    return f"<h3>{_e(title)}</h3><table><tr>{head}</tr>{body}</table>"


def _positions(view: ProfileView) -> str:
    headers = ("Venue", "Symbol", "Side", "Qty", "Entry", "Stop", "Stop mode", "Leverage",
               "Liquidation", "Margin", "Realized")  # fmt: skip
    rows = [
        (
            p.venue,
            p.symbol,
            p.side,
            p.qty,
            p.avg_entry,
            p.stop,
            p.stop_mode,
            p.leverage,
            p.liquidation_price,
            p.margin,
            p.realized_pnl,
        )
        for p in view.positions
    ]
    return _table("Open positions", headers, rows)


def _orders(view: ProfileView) -> str:
    headers = ("Venue", "Symbol", "Role", "Side", "Type", "Status", "Qty", "Filled", "Price",
               "Created")  # fmt: skip
    rows = [
        (
            o.venue,
            o.symbol,
            o.role,
            o.side,
            o.type,
            o.status,
            o.qty,
            o.filled_qty,
            o.price,
            o.created_at,
        )
        for o in view.orders
    ]
    return _table("Active orders (incl. protective stops)", headers, rows)


def _signals(view: ProfileView) -> str:
    headers = ("Time", "Strategy", "Venue", "Symbol", "Direction", "Risk", "Check", "Reason",
               "Rationale")  # fmt: skip
    rows = [
        (
            s.at,
            s.strategy,
            s.venue,
            s.symbol,
            s.direction,
            s.decision,
            s.failed_check,
            s.reason,
            s.rationale,
        )
        for s in view.signals
    ]
    return _table("Recent signals and risk decisions", headers, rows)


def _reconciliations(view: ProfileView) -> str:
    rows = [(r.venue, r.status, r.diffs, r.at) for r in view.reconciliations]
    return _table("Last reconciliation", ("Venue", "Status", "Differences", "At"), rows)


def _strategies(view: ProfileView) -> str:
    rows = [(s.name, s.status, s.version, s.timeframe, s.symbols) for s in view.strategies]
    table = _table("Active strategies", ("Name", "Status", "Version", "Timeframe", "Symbols"), rows)
    if view.strategy_errors:
        table += f'<p class="warn">{view.strategy_errors} SKILL.md file(s) failed to load</p>'
    return table


def _board(board: BoardView) -> str:
    """Papan pipeline: hanya analisis/usulan. Semua teks dari state.db lewat `_e`."""
    head = "<h3>Papan pipeline (analisis, bukan order)</h3>"
    if not board.available or not board.runs:
        return f'{head}<p class="muted">{_e(board.note or "belum ada")}</p>'
    runs = _table(
        "Run terbaru",
        ("Run", "Name", "Trigger", "Status", "Age", "Tasks"),
        [(r.id, r.name, r.trigger, r.status, r.age, r.tasks) for r in board.runs],
    )
    tasks = _table(
        "Tugas",
        ("Run", "Task", "Kind", "Status", "Attempts", "Error"),
        [(t.run_id, t.key, t.kind, t.status, t.attempts, t.error) for t in board.tasks],
    )
    return head + runs + tasks + _breakers(board) + _proposal(board)  # fmt: skip


def _breakers(board: BoardView) -> str:
    if not board.breakers:
        return '<h3>Pemutus sirkuit terbuka</h3><p class="muted">none</p>'
    items = "".join(
        f"<li>{_e(b.kind)}: {_e(b.state)} until {_e(b.until)}</li>" for b in board.breakers
    )
    return f'<h3>Pemutus sirkuit terbuka</h3><ul class="warn">{items}</ul>'


def _proposal(board: BoardView) -> str:
    if not board.proposal:
        return '<h3>Usulan sintesis terbaru</h3><p class="muted">belum ada</p>'
    label = _e(board.proposal_label.upper())
    return (
        f"<h3>Usulan sintesis terbaru — {label}</h3>"
        f'<p class="muted">run {_e(board.proposal_run)} · {_e(board.proposal_at)}</p>'
        f'<div class="proposal">{_e(board.proposal)}</div>'
        '<p class="muted">Ini usulan, bukan order: tidak ada yang dieksekusi. Order tetap hanya'
        " lewat Risk Engine &rarr; OMS.</p>"
    )


def _notices(notices: Sequence[str]) -> str:
    if not notices:
        return '<h3>Recent notices</h3><p class="muted">none</p>'
    items = "".join(f"<li>{_e(n)}</li>" for n in notices)
    return f"<h3>Recent notices</h3><ul>{items}</ul>"


def session_expired_page() -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>TAOS dashboard</title><style>{_STYLE}</style></head><body>"
        "<h1>TAOS dashboard</h1><p>Your session expired or the server restarted."
        " Open the <code>?token=</code> link again (or send an"
        " <code>Authorization: Bearer</code> header).</p></body></html>"
    )


def summary_json(views: Sequence[ProfileView], *, now: datetime) -> bytes:
    payload = {
        "generated_at": now.isoformat(),
        "read_only": True,
        "profiles": [dataclasses.asdict(v) for v in views],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
