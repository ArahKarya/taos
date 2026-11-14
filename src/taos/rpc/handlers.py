"""Metode RPC di daemon (F4-1). Juga dipakai langsung oleh gateway (F4-3) di proses yang sama.

Hanya baca dan kendali darurat. Tidak ada metode yang mengubah batas risiko, allowlist, config,
atau kunci (aturan #2). `kill`/`panic` ditegakkan seketika di sini, tanpa antrian agent (FR-GW-04).
"""

import dataclasses
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from taos.journal.decimal_codec import from_db
from taos.oms.journal import WIB
from taos.oms.panic import enforce, open_positions
from taos.oms.reconcile import reconcile
from taos.operator import OPERATOR_ACTOR, position_rows, resume_in, status_from
from taos.review.regime_service import RegimeService
from taos.review.render import DEFAULT_LIMIT, review_json
from taos.review.trades import open_readonly
from taos.risk.snapshot import KillMode
from taos.rpc import reads
from taos.runtime import TradingRuntime

# `market`, `candles`, `activity`: baca-saja untuk dashboard (U1, Monitor Live), tanpa I/O
# jaringan (rpc/reads.py).
METHODS = (
    "status", "positions", "pnl", "why", "market", "candles", "activity", "regime",
    "trade_review", "kill", "panic", "resume", "reconcile",
)  # fmt: skip
MAX_REVIEW = 200
_PERIODS = {"today": None, "7d": timedelta(days=7), "30d": timedelta(days=30), "all": None}
Handler = Callable[[dict[str, object]], object]


class DaemonControl:
    def __init__(self, runtime: TradingRuntime, *, actor: str = OPERATOR_ACTOR) -> None:
        self._runtime = runtime
        self._actor = actor
        self._started = time.monotonic()
        self._regime = RegimeService(runtime.market)

    def handlers(self) -> dict[str, Handler]:
        return {name: getattr(self, name) for name in METHODS}

    # --- baca ------------------------------------------------------------------------------

    def status(self, _params: dict[str, object]) -> dict[str, object]:
        runtime = self._runtime
        with runtime.oms.lock:
            state = status_from(runtime.connection, pid=os.getpid())
        result = dataclasses.asdict(state)
        result["via_daemon"] = True
        result["daemon"] = {
            "mode": runtime.config.mode,
            "venue": runtime.venue.name,
            "uptime_s": int(time.monotonic() - self._started),
            "loops": {
                "sync": runtime.syncer.alive(),
                "reconcile": runtime.reconciler.alive(),
            },
            # B51: jalur harga aktif (websocket / rest / fallback) per feed.
            "marketdata": {
                "agent": runtime.feed.transport(),
                "guardian": runtime.guardian_feed.transport(),
            },
        }
        return result

    def positions(self, _params: dict[str, object]) -> dict[str, object]:
        with self._runtime.oms.lock:
            return {"positions": position_rows(self._runtime.oms.journal)}

    def pnl(self, params: dict[str, object]) -> dict[str, object]:
        period = params.get("period", "today")
        if period not in _PERIODS:
            raise ValueError(f"period must be one of {', '.join(_PERIODS)}")
        oms = self._runtime.oms
        conn = oms.journal.connection
        with oms.lock:
            row = conn.execute(
                "SELECT equity, at FROM pnl_snapshots ORDER BY at DESC, rowid DESC LIMIT 1"
            ).fetchone()
            first = conn.execute(
                "SELECT equity FROM pnl_snapshots WHERE at >= ? ORDER BY at, rowid LIMIT 1",
                (_period_start(str(period)),),
            ).fetchone()
            realized = oms.journal.realized_total(oms.venue.name)
        change = from_db(row[0]) - from_db(first[0]) if row and first else None
        return {
            "realized_total": realized,
            "equity": str(row[0]) if row else None,
            "equity_at": str(row[1]) if row else None,
            "period": period,
            "change": change,
        }

    def why(self, params: dict[str, object]) -> dict[str, object]:
        """Alasan sebuah order (FR-GW-03 `/why`): intent, keputusan risk, status. Id boleh
        awalan (min. 6 karakter) atau client_order_id lengkap."""
        key = params.get("order")
        if not isinstance(key, str) or len(key) < 6:
            raise ValueError("order id must be at least 6 characters")
        oms = self._runtime.oms
        # % dan _ diperlakukan harfiah (bukan wildcard): tanpa enumerasi/pemindaian (#77).
        prefix = key.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with oms.lock:
            rows = oms.journal.connection.execute(_WHY_SQL, (prefix, key)).fetchall()
        if not rows:
            raise ValueError(f"no order matches {key!r}")
        if len(rows) > 1:
            raise ValueError(f"several orders match {key!r}; give more characters")
        names = ("order", "role", "status", "side", "symbol", "qty", "origin", "rationale",
                 "decision", "failed_check", "created_at")  # fmt: skip
        return dict(zip(names, (str(v) if v is not None else "-" for v in rows[0]), strict=True))

    def market(self, _params: dict[str, object]) -> dict[str, object]:
        return reads.market(self._runtime)

    def candles(self, params: dict[str, object]) -> dict[str, object]:
        return reads.candles(self._runtime, params, lambda: datetime.now(UTC))

    def activity(self, params: dict[str, object]) -> dict[str, object]:
        return reads.activity(params)

    def trade_review(self, params: dict[str, object]) -> dict[str, object]:
        """Tinjauan trade tertutup (hanya baca): agregat + per-trade dari ledger `trades`."""
        limit = params.get("limit", DEFAULT_LIMIT)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_REVIEW:
            raise ValueError(f"limit must be an integer 1..{MAX_REVIEW}")
        # Koneksi hanya-baca sendiri: bacaan ini tidak menunggu (atau menahan) lock order-flow.
        with open_readonly(self._runtime.paths.trades_db) as conn:
            return dict(review_json(conn, limit=limit))

    def regime(self, params: dict[str, object]) -> dict[str, object]:
        """Bacaan regime tiap simbol allowlist lewat jalur candle yang sama dengan strategi."""
        timeframe = params.get("timeframe", "1h")
        if not isinstance(timeframe, str):
            raise ValueError("timeframe must be a string")
        runtime = self._runtime
        symbols = runtime.config.risk.allowlist.get(runtime.venue.name, ())
        with runtime.oms.lock:
            perp = runtime.venue.capabilities().perp
        return dict(self._regime.read(symbols, timeframe, short_capable=perp))

    # --- kendali darurat -------------------------------------------------------------------

    def kill(self, params: dict[str, object]) -> dict[str, object]:
        return self._switch("kill", _venue(params))

    def panic(self, params: dict[str, object]) -> dict[str, object]:
        result = self._switch("panic", _venue(params))
        result["remaining_positions"] = open_positions(self._runtime.oms)
        return result

    def resume(self, params: dict[str, object]) -> dict[str, object]:
        oms = self._runtime.oms
        with oms.lock:
            resume_in(oms.killswitch, _venue(params), actor=self._actor)
            state = oms.killswitch.state()
        return {"global_mode": state.global_mode, "venue_modes": dict(state.venues)}

    def reconcile(self, _params: dict[str, object]) -> dict[str, object]:
        return {"status": reconcile(self._runtime.oms)}

    def _switch(self, mode: KillMode, venue: str | None) -> dict[str, object]:
        oms = self._runtime.oms
        with oms.lock:
            state = oms.killswitch.state()
            current = state.global_mode if venue is None else state.venues.get(venue)
            if current != mode:  # CLI sudah mencatat di DB; jangan gandakan event
                oms.killswitch.activate(
                    mode=mode, trigger="operator", actor=self._actor, venue=venue
                )
            done = enforce(oms)
        return {"mode": done.mode, "cancelled": done.cancelled, "closed": done.closed}


_WHY_SQL = (
    "SELECT o.id, o.role, o.status, i.side, i.symbol, i.qty, i.origin, i.rationale,"
    " d.decision, d.failed_check, o.created_at"
    " FROM orders o JOIN order_intents i ON i.id = o.intent_id"
    " LEFT JOIN risk_decisions d ON d.intent_id = i.id"
    " WHERE o.id LIKE ? ESCAPE '\\' OR o.client_order_id = ?"
    " GROUP BY o.id LIMIT 2"
)


def _period_start(period: str) -> str:
    now = datetime.now(UTC)
    if period == "all":
        return ""
    delta = _PERIODS[period]
    if delta is None:  # hari ini menurut WIB, sama dengan batas rugi harian (R15)
        local = now + WIB
        return (local.replace(hour=0, minute=0, second=0, microsecond=0) - WIB).isoformat()
    return (now - delta).isoformat()


def daemon_handlers(runtime: TradingRuntime) -> dict[str, Handler]:
    return DaemonControl(runtime).handlers()


def _venue(params: dict[str, object]) -> str | None:
    venue = params.get("venue")
    if venue is None:
        return None
    if not isinstance(venue, str) or not venue:
        raise ValueError("venue must be a non-empty string")
    return venue
