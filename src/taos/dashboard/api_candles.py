"""`/profiles/{p}/candles` (U1): candle tertutup dari cache daemon + penanda entry/exit/stop.

Dashboard tidak punya internet; candle hanya dari daemon yang berjalan (RPC `candles`, cache
`market.duckdb`). Daemon mati = 503 `unavailable`; tidak ada candle karangan. Penanda dari journal.
"""

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, cast

from taos.dashboard.api_journal import Json, Result, Row, num, text
from taos.dashboard.apictx import ProfileContext, unavailable
from taos.dashboard.apijson import ApiError, dec, iso
from taos.dashboard.daemon import DaemonReader, DaemonReadError
from taos.dashboard.skills_ro import load_strategies
from taos.marketdata.source import TIMEFRAMES
from taos.runtime import running_pid

CANDLE_TTL_S = 10
MAX_CANDLES = 1000
_ENTRY_ROLES = {"entry"}
# Asal candle dari daemon (RPC `candles`): cache pasar daemon dan/atau Data Hub lokal.
_SOURCES = {"cache": "daemon_cache", "hub": "data_hub", "cache+hub": "daemon_cache+data_hub"}
_MARKERS = (
    "SELECT f.at, f.price, f.qty, i.side, o.role, o.id FROM fills f"
    " JOIN orders o ON o.id = f.order_id JOIN order_intents i ON i.id = o.intent_id"
    " WHERE f.at >= ? AND f.at <= ? AND i.symbol = ? ORDER BY f.at LIMIT 500"
)
_STOP = (
    "SELECT stop_price, qty, stop_order_id FROM positions WHERE symbol = ?"
    " AND stop_price IS NOT NULL"
)


def _params(ctx: ProfileContext) -> tuple[str, str, int, str | None]:
    symbol = ctx.query.text("symbol")
    timeframe = ctx.query.get("timeframe")
    if not symbol:
        raise ApiError(400, "bad_request", "symbol is required")
    if timeframe is None or timeframe not in TIMEFRAMES:
        raise ApiError(400, "bad_request", f"timeframe must be one of {', '.join(TIMEFRAMES)}")
    limit = ctx.query.limit(default=200, maximum=MAX_CANDLES)
    venue = ctx.query.text("venue")
    # B58: hanya simbol/venue yang dikenal profil ini; peer tidak bisa memaksa daemon memindai
    # kombinasi acak di cache (setiap kombinasi asing ditolak sebelum RPC).
    if symbol not in known_symbols(ctx):
        raise ApiError(
            400, "bad_request", "symbol is not in this profile's allowlist or strategies"
        )
    if venue is not None and venue not in known_venues(ctx):
        raise ApiError(400, "bad_request", "venue is not configured in this profile")
    return symbol, timeframe, limit, venue


def known_symbols(ctx: ProfileContext) -> set[str]:
    found = {s for symbols in ctx.config.risk.allowlist.values() for s in symbols}
    found.update(s for strategy in load_strategies(ctx.paths.skills).strategies
                 for s in strategy.spec.symbols)  # fmt: skip
    return found


def known_venues(ctx: ProfileContext) -> set[str]:
    found = set(ctx.config.venues) | set(ctx.config.risk.allowlist)
    found.update(v.exchange for v in ctx.config.venues.values() if v.exchange)
    return found


def _plain(value: Any) -> str:
    # Nilai dari RPC dipercaya hanya sebagai string desimal; selain itu jawaban daemon ditolak.
    if not isinstance(value, str):
        raise unavailable("daemon sent an unreadable candle")
    try:
        return dec(Decimal(value)) or "0"
    except InvalidOperation:
        raise unavailable("daemon sent an unreadable candle") from None


def _candle(raw: Any) -> Json:
    if not isinstance(raw, dict):
        raise unavailable("daemon sent an unreadable candle")
    item = cast("dict[str, Any]", raw)
    at = iso(str(item.get("open_time")))
    if at is None:
        raise unavailable("daemon sent an unreadable candle")
    values = {k: _plain(item.get(k)) for k in ("open", "high", "low", "close", "volume")}
    return {"open_time": at, **values}


def _fetch(ctx: ProfileContext, reader: DaemonReader, params: dict[str, object]) -> dict[str, Any]:
    if running_pid(ctx.paths) is None:
        raise unavailable("daemon is not running; candles come only from the running daemon")
    try:
        return reader.read(ctx.paths, "candles", params, ttl_s=CANDLE_TTL_S)
    except DaemonReadError as exc:
        raise unavailable(str(exc)) from None


def _marker(row: Row) -> Json:
    at, price, qty, side, role, order_id = row
    kind = "entry" if role in _ENTRY_ROLES else "exit"
    return {
        "kind": kind,
        "at": iso(str(at)),
        "price": num(price),
        "qty": num(qty),
        "side": str(side),
        "order_id": str(order_id),
    }


def _markers(ctx: ProfileContext, symbol: str, candles: list[Json]) -> list[Json]:
    found: list[Json] = []
    if candles:
        start = datetime.fromisoformat(str(candles[0]["open_time"]).replace("Z", "+00:00"))
        rows = ctx.conn.execute(_MARKERS, (start.isoformat(), ctx.now.isoformat(), symbol))
        found = [_marker(r) for r in rows.fetchall()]
    for stop, qty, order_id in ctx.conn.execute(_STOP, (symbol,)).fetchall():
        side = "sell" if Decimal(str(qty)) > 0 else "buy"
        found.append(
            {
                "kind": "stop",
                "at": None,
                "price": num(stop),
                "qty": dec(abs(Decimal(str(qty)))),
                "side": side,
                "order_id": text(order_id),
            }
        )
    return found


def candles(ctx: ProfileContext, reader: DaemonReader) -> Result:
    symbol, timeframe, limit, venue = _params(ctx)
    params: dict[str, object] = {"symbol": symbol, "timeframe": timeframe, "limit": limit}
    if venue:
        params["venue"] = venue
    result = _fetch(ctx, reader, params)
    raw = result.get("candles")
    rows = [_candle(c) for c in raw] if isinstance(raw, list) else []  # pyright: ignore[reportUnknownVariableType]
    data = {
        "venue": str(result.get("venue") or venue or ""),
        "symbol": symbol,
        "timeframe": timeframe,
        "source": _SOURCES.get(str(result.get("source")), "daemon_cache"),
        "candles": rows,
        "markers": _markers(ctx, symbol, rows),
    }
    return data, {}
