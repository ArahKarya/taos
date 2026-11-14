"""`/profiles/{p}/trade-review` dan `/profiles/{p}/regime`: dua bacaan operator, hanya-baca.

- `trade-review`: dihitung dari ledger `trades` lewat koneksi `mode=ro` (tanpa daemon).
- `regime`: dihitung daemon dari candle yang sama dengan strategi (RPC `regime` di socket UI);
  dashboard tidak punya internet. Daemon mati = 503 `unavailable`, tidak ada data karangan.

Jawaban daemon divalidasi ulang: hanya kunci yang dikenal, angka berbentuk desimal, kode pendek,
dan rasional berbentuk teks regime (huruf, angka, tanda baca angka). Tidak ada teks bebas.
"""

import re
from typing import Any, cast

from taos.dashboard.api_journal import Json, Result
from taos.dashboard.apictx import ProfileContext, ProfileFiles, unavailable
from taos.dashboard.apijson import ApiError, iso
from taos.dashboard.daemon import DaemonReader, DaemonReadError
from taos.marketdata.source import TIMEFRAMES
from taos.review.render import DEFAULT_LIMIT, review_json

REGIME_TTL_S = 30.0
DEFAULT_TIMEFRAME = "1h"
_NUMBER = re.compile(r"^-?[0-9]{1,30}(\.[0-9]{1,18})?$")
_RATIONALE = re.compile(r"^[A-Za-z0-9 .,=%>/_+-]{0,240}$")
_SIDES = frozenset({"long", "short"})
_ROW_NUMBERS = ("close", "rsi", "atr", "atr_pct", "atr_rank", "er")
_TRENDS = frozenset({"up", "down", "mixed"})
_STRUCTURES = frozenset({"trend", "range"})
_SPEC_INTS = ("trend_ema", "atr_period", "vol_lookback", "er_period", "rsi_period")


def trade_review(ctx: ProfileContext) -> Result:
    limit = ctx.query.limit(default=DEFAULT_LIMIT, maximum=200)
    data = review_json(ctx.conn, limit=limit)
    # Waktu dalam format API (UTC, `Z`), sama dengan route trades.
    trades = [{**t, "opened_at": iso(t["opened_at"]), "closed_at": iso(t["closed_at"])}
              for t in data["trades"]]  # fmt: skip
    return {**data, "trades": trades}, {}


def regime(ctx: ProfileFiles, reader: DaemonReader) -> Result:
    timeframe = ctx.query.get("timeframe") or DEFAULT_TIMEFRAME
    if timeframe not in TIMEFRAMES:
        raise ApiError(400, "bad_request", f"timeframe must be one of {', '.join(TIMEFRAMES)}")
    try:
        raw = reader.read(ctx.paths, "regime", {"timeframe": timeframe}, ttl_s=REGIME_TTL_S)
    except DaemonReadError as exc:
        raise unavailable(str(exc)) from None
    return _clean(raw, timeframe), {}


def _bad() -> ApiError:
    return unavailable("daemon sent an unreadable regime reading")


def _number(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _NUMBER.match(value):
        raise _bad()
    return value


def _clean(raw: dict[str, Any], timeframe: str) -> Json:
    rows = raw.get("symbols")
    spec = raw.get("spec")
    if (
        raw.get("timeframe") != timeframe
        or not isinstance(rows, list)
        or not isinstance(spec, dict)
    ):
        raise _bad()
    return {
        "timeframe": timeframe,
        "short_capable": raw.get("short_capable") is True,
        "spec": _spec(cast("dict[str, Any]", spec)),
        "symbols": [_row(r) for r in cast("list[Any]", rows)],
    }


def _spec(spec: dict[str, Any]) -> Json:
    out: Json = {"er_min": _number(spec.get("er_min"))}
    for name in _SPEC_INTS:
        value = spec.get(name)
        if isinstance(value, bool) or not isinstance(value, int):
            raise _bad()
        out[name] = value
    return dict(sorted(out.items()))


def _row(raw: Any) -> Json:
    if not isinstance(raw, dict):
        raise _bad()
    item = cast("dict[str, Any]", raw)
    symbol, allowed = item.get("symbol"), item.get("allowed")
    if (
        not isinstance(symbol, str)
        or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,40}", symbol)
        or not isinstance(allowed, list)
        or not set(cast("list[Any]", allowed)) <= _SIDES
    ):
        raise _bad()
    rationale = item.get("rationale")
    error = item.get("error")
    out: Json = {
        "symbol": symbol,
        "ok": item.get("ok") is True,
        "error": error if error in {None, "no_data"} else "no_data",
        "allowed": sorted(cast("list[str]", allowed)),
        "rationale": rationale
        if isinstance(rationale, str) and _RATIONALE.match(rationale)
        else None,
        "trend": item.get("trend") if item.get("trend") in _TRENDS else None,
        "structure": item.get("structure") if item.get("structure") in _STRUCTURES else None,
    }
    out.update({name: _number(item.get(name)) for name in _ROW_NUMBERS})
    return out
