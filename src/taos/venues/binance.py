"""Venue Binance spot (FR-VEN, F3-1) di atas endpoint mentah CCXT.

Method terpadu CCXT memakai float untuk harga dan qty; aturan proyek melarang float untuk uang.
Karena itu adapter ini memanggil endpoint REST Binance lewat method implisit CCXT
(`private_post_order` dan seterusnya) dengan nilai string, dan membaca respons string menjadi
`Decimal`. CCXT tetap dipakai untuk penandatanganan, sinkron jam, rate limit, dan pemetaan error.

- `newClientOrderId` = `client_order_id` OMS, jadi order ganda tidak pernah dieksekusi dua kali.
- Stop proteksi: `STOP_LOSS` bila diizinkan simbol, jika tidak `STOP_LOSS_LIMIT` dengan harga limit
  di bawah trigger sebesar `stop_limit_buffer_pct`. Simbol tanpa keduanya = venue tanpa stop native.
- Pesan error dari Binance dibersihkan menjadi kode + pesan singkat; URL bertanda tangan dan kunci
  tidak pernah ikut.
"""

import json
import logging
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Protocol, cast

import ccxt  # pyright: ignore[reportMissingTypeStubs]

from taos.domain.rounding import round_price
from taos.domain.types import (
    Balance,
    Fill,
    MarketRules,
    OrderStatus,
    OrderType,
    Side,
    VenueAck,
    VenueOrder,
)
from taos.marketdata.binance_public import to_venue_symbol
from taos.venues.base import OrderRequest, VenueCapabilities, VenueError

_log = logging.getLogger("taos.venues")
_ZERO = Decimal(0)
_HUNDRED = Decimal(100)
_STOP_TYPES = ("STOP_LOSS", "STOP_LOSS_LIMIT")
_STATUS: dict[str, OrderStatus] = {
    "NEW": "SUBMITTED",
    "PENDING_NEW": "SUBMITTED",
    "PARTIALLY_FILLED": "PARTIALLY_FILLED",
    "FILLED": "FILLED",
    "CANCELED": "CANCELLED",
    "PENDING_CANCEL": "SUBMITTED",
    "REJECTED": "VENUE_REJECTED",
    "EXPIRED": "EXPIRED",
    "EXPIRED_IN_MATCH": "EXPIRED",
}
_TRANSIENT = (ccxt.NetworkError, ccxt.InvalidNonce)
_ORDER_REJECTED = (ccxt.InsufficientFunds, ccxt.InvalidOrder, ccxt.BadSymbol, ccxt.BadRequest)
_CODE = re.compile(r'"code"\s*:\s*(-?\d+)')
_MSG = re.compile(r'"msg"\s*:\s*"([^"]{0,200})"')

Json = dict[str, object]


class RawBinance(Protocol):
    """Endpoint REST Binance spot yang dipakai (method implisit CCXT, parameter string)."""

    def public_get_exchangeinfo(self, params: Mapping[str, object]) -> object: ...

    def private_get_account(self, params: Mapping[str, object]) -> object: ...

    def private_post_order(self, params: Mapping[str, object]) -> object: ...

    def private_delete_order(self, params: Mapping[str, object]) -> object: ...

    def private_get_order(self, params: Mapping[str, object]) -> object: ...

    def private_get_openorders(self, params: Mapping[str, object]) -> object: ...

    def private_get_mytrades(self, params: Mapping[str, object]) -> object: ...

    def sapi_get_account_apirestrictions(self, params: Mapping[str, object]) -> object: ...

    def public_get_time(self, params: Mapping[str, object]) -> object: ...


@dataclass(frozen=True)
class _Market:
    rules: MarketRules
    order_types: frozenset[str]
    trading: bool


def _utcnow() -> datetime:
    return datetime.now(UTC)


class BinanceVenue:
    def __init__(
        self,
        name: str,
        client: RawBinance,
        symbols: tuple[str, ...],
        *,
        stop_limit_buffer_pct: Decimal = Decimal(3),
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self.name = name
        self._client = client
        self._symbols = symbols
        self._buffer = stop_limit_buffer_pct / _HUNDRED
        self._clock = clock
        self._markets: dict[str, _Market] = {}
        self._known: dict[str, tuple[str, OrderType]] = {}  # cid -> (simbol, tipe permintaan)
        self._order_cids: dict[str, str] = {}  # orderId venue -> cid
        self._lock = threading.Lock()

    # --- aturan pasar dan kemampuan -------------------------------------------------------

    def capabilities(self) -> VenueCapabilities:
        # Satu simbol tanpa tipe stop membuat seluruh venue dijaga stop guardian (fail-safe).
        native = all(self._market(s).order_types & set(_STOP_TYPES) for s in self._symbols)
        return VenueCapabilities(native_stop=bool(native))

    def market_rules(self, symbol: str) -> MarketRules:
        return self._market(symbol).rules

    def is_tradable(self, symbol: str) -> bool:
        try:
            return self._market(symbol).trading
        except (KeyError, LookupError, VenueError):
            return False

    def stop_types(self, symbol: str) -> frozenset[str]:
        """Tipe stop yang diizinkan simbol (untuk `taos doctor`)."""
        return self._market(symbol).order_types & set(_STOP_TYPES)

    def _market(self, symbol: str) -> _Market:
        with self._lock:
            cached = self._markets.get(symbol)
        if cached is not None:
            return cached
        body = self._call(self._client.public_get_exchangeinfo, {"symbol": to_venue_symbol(symbol)})
        symbols = _list(_obj(body).get("symbols"))
        if not symbols:
            raise KeyError(symbol)
        market = _parse_market(symbol, _obj(symbols[0]))
        with self._lock:
            self._markets[symbol] = market
        return market

    # --- akun ------------------------------------------------------------------------------

    def balances(self) -> Mapping[str, Balance]:
        body = self._call(self._client.private_get_account, {"omitZeroBalances": "true"})
        balances: dict[str, Balance] = {}
        for row in _list(_obj(body).get("balances")):
            entry = _obj(row)
            asset = str(entry.get("asset"))
            free, locked = _dec(entry.get("free")), _dec(entry.get("locked"))
            if free > 0 or locked > 0:
                balances[asset] = Balance(asset, free, locked)
        return balances

    def withdrawals_enabled(self) -> bool | None:
        """FR-VEN-06: True/False dari pembatasan kunci API; None bila tidak bisa diperiksa."""
        try:
            body = self._call(self._client.sapi_get_account_apirestrictions, {})
        except VenueError:
            return None  # testnet tidak punya endpoint ini
        value = _obj(body).get("enableWithdrawals")
        return value if isinstance(value, bool) else None

    # --- order -----------------------------------------------------------------------------

    def place(self, order: OrderRequest) -> VenueAck:
        params = self._order_params(order)
        if isinstance(params, VenueAck):
            return params
        with self._lock:
            self._known[order.client_order_id] = (order.symbol, order.type)
        try:
            body = self._client.private_post_order(params)
        except _ORDER_REJECTED as exc:
            reason = _clean(exc)
            if "duplicate" in reason.lower():
                existing = self.get_order(order.client_order_id)
                if existing is not None:
                    return VenueAck(order.client_order_id, True, existing.status,
                                    existing.venue_order_id)  # fmt: skip
            return VenueAck(order.client_order_id, False, "VENUE_REJECTED", None, reason)
        except Exception as exc:
            raise _venue_error(exc) from None
        placed = _obj(body)
        venue_id = str(placed.get("orderId", ""))
        with self._lock:
            self._order_cids[venue_id] = order.client_order_id
        status = _STATUS.get(str(placed.get("status")), "SUBMITTED")
        accepted = status != "VENUE_REJECTED"
        return VenueAck(order.client_order_id, accepted, status, venue_id if accepted else None)

    def _order_params(self, order: OrderRequest) -> dict[str, object] | VenueAck:
        rules = self.market_rules(order.symbol)
        params: dict[str, object] = {
            "symbol": to_venue_symbol(order.symbol),
            "side": order.side.upper(),
            "quantity": _s(order.qty),
            "newClientOrderId": order.client_order_id,
            "newOrderRespType": "RESULT",
        }
        if order.type == "market":
            params["type"] = "MARKET"
            return params
        if order.type == "limit" and order.limit_price is not None:
            params.update(type="LIMIT", timeInForce="GTC", price=_s(order.limit_price))
            return params
        if order.type == "stop_market" and order.trigger_price is not None:
            return self._stop_params(order, rules, params)
        return VenueAck(order.client_order_id, False, "VENUE_REJECTED", None,
                        f"order type {order.type} is not supported on Binance spot")  # fmt: skip

    def _stop_params(
        self, order: OrderRequest, rules: MarketRules, params: dict[str, object]
    ) -> dict[str, object] | VenueAck:
        assert order.trigger_price is not None  # noqa: S101 - dicek pemanggil
        allowed = self._market(order.symbol).order_types
        params["stopPrice"] = _s(order.trigger_price)
        if "STOP_LOSS" in allowed:
            params["type"] = "STOP_LOSS"
            return params
        if "STOP_LOSS_LIMIT" in allowed:
            # Limit di sisi yang menjamin eksekusi wajar setelah trigger; gap lebih dalam dari
            # buffer membuat stop tidak terisi, dan rekonsiliasi/guardian yang menanganinya (F3-3).
            factor = 1 - self._buffer if order.side == "sell" else 1 + self._buffer
            limit = round_price(order.trigger_price * factor, rules.tick_size, side=order.side)
            params.update(type="STOP_LOSS_LIMIT", timeInForce="GTC", price=_s(limit))
            return params
        return VenueAck(order.client_order_id, False, "VENUE_REJECTED", None,
                        f"{order.symbol} allows no stop order type")  # fmt: skip

    def cancel(self, client_order_id: str) -> VenueAck:
        symbol = self._symbol_of(client_order_id)
        if symbol is None:
            return VenueAck(client_order_id, False, "VENUE_REJECTED", None, "unknown order")
        params = {"symbol": to_venue_symbol(symbol), "origClientOrderId": client_order_id}
        try:
            body = self._client.private_delete_order(params)
        except ccxt.OrderNotFound:
            current = self.get_order(client_order_id)
            status = current.status if current else "EXPIRED"
            return VenueAck(client_order_id, False, status, None, "order is no longer open")
        except Exception as exc:
            raise _venue_error(exc) from None
        status = _STATUS.get(str(_obj(body).get("status")), "CANCELLED")
        return VenueAck(client_order_id, True, status, str(_obj(body).get("orderId", "")))

    def get_order(self, client_order_id: str) -> VenueOrder | None:
        symbols = self._candidates(client_order_id)
        for symbol in symbols:
            params = {"symbol": to_venue_symbol(symbol), "origClientOrderId": client_order_id}
            try:
                body = self._client.private_get_order(params)
            except ccxt.OrderNotFound:
                continue
            except Exception as exc:
                raise _venue_error(exc) from None
            return self._venue_order(symbol, _obj(body))
        return None

    def open_orders(self) -> tuple[VenueOrder, ...]:
        orders: list[VenueOrder] = []
        for symbol in self._symbols:
            body = self._call(
                self._client.private_get_openorders, {"symbol": to_venue_symbol(symbol)}
            )
            orders.extend(self._venue_order(symbol, _obj(row)) for row in _list(body))
        return tuple(orders)

    def fetch_fills(self, since: datetime) -> tuple[Fill, ...]:
        start = str(int(since.timestamp() * 1000))
        fills: list[Fill] = []
        for symbol in self._symbols:
            body = self._call(
                self._client.private_get_mytrades,
                {"symbol": to_venue_symbol(symbol), "startTime": start, "limit": "1000"},
            )
            for row in _list(body):
                fill = self._fill(symbol, _obj(row))
                if fill is not None:
                    fills.append(fill)
        return tuple(sorted(fills, key=lambda f: (f.at, f.venue_fill_id)))

    # --- bantu -----------------------------------------------------------------------------

    def _fill(self, symbol: str, row: Json) -> Fill | None:
        order_id = str(row.get("orderId", ""))
        cid = self._cid_for(symbol, order_id)
        if cid is None:
            return None  # trade di luar TAOS: rekonsiliasi yang melaporkannya, bukan diadopsi
        side: Side = "buy" if row.get("isBuyer") else "sell"
        at = datetime.fromtimestamp(int(str(row.get("time", "0"))) / 1000, tz=UTC)
        return Fill(
            self.name, str(row.get("id")), cid, symbol, side, _dec(row.get("qty")),
            _dec(row.get("price")), _dec(row.get("commission")),
            str(row.get("commissionAsset", "")), at,
        )  # fmt: skip

    def _cid_for(self, symbol: str, order_id: str) -> str | None:
        with self._lock:
            known = self._order_cids.get(order_id)
        if known is not None:
            return known
        try:
            body = self._call(
                self._client.private_get_order,
                {"symbol": to_venue_symbol(symbol), "orderId": order_id},
            )
        except VenueError:
            return None
        cid = str(_obj(body).get("clientOrderId", ""))
        if not cid.startswith("taos-"):
            return None
        with self._lock:
            self._order_cids[order_id] = cid
        return cid

    def _venue_order(self, symbol: str, row: Json) -> VenueOrder:
        cid = str(row.get("clientOrderId", ""))
        with self._lock:
            known = self._known.get(cid)
        kind = known[1] if known else _order_type(str(row.get("type", "")))
        stop = _dec(row.get("stopPrice"))
        limit = _dec(row.get("price"))
        return VenueOrder(
            client_order_id=cid,
            venue_order_id=str(row.get("orderId", "")),
            symbol=symbol,
            side="buy" if str(row.get("side")).upper() == "BUY" else "sell",
            type=kind,
            qty=_dec(row.get("origQty")),
            filled_qty=_dec(row.get("executedQty")),
            status=_STATUS.get(str(row.get("status")), "SUBMITTED"),
            limit_price=limit if limit > 0 else None,
            trigger_price=stop if stop > 0 else None,
        )

    def _symbol_of(self, client_order_id: str) -> str | None:
        with self._lock:
            known = self._known.get(client_order_id)
        if known is not None:
            return known[0]
        found = self.get_order(client_order_id)
        return found.symbol if found else None

    def _candidates(self, client_order_id: str) -> tuple[str, ...]:
        with self._lock:
            known = self._known.get(client_order_id)
        # Setelah restart simbol order belum diketahui: tanyakan per simbol allowlist (sedikit).
        return (known[0],) if known else self._symbols

    def _call(self, method: Callable[[Mapping[str, object]], object], params: Json) -> object:
        try:
            return method(params)
        except Exception as exc:
            raise _venue_error(exc) from None


def _parse_market(symbol: str, info: Json) -> _Market:
    filters = {str(_obj(f).get("filterType")): _obj(f) for f in _list(info.get("filters"))}
    price = filters.get("PRICE_FILTER", {})
    lot = filters.get("LOT_SIZE", {})
    notional = filters.get("NOTIONAL") or filters.get("MIN_NOTIONAL") or {}
    base, _, quote = symbol.partition("/")
    rules = MarketRules(
        symbol, base, quote, _dec(price.get("tickSize")), _dec(lot.get("stepSize")),
        _dec(lot.get("minQty")), _dec(notional.get("minNotional")),
    )  # fmt: skip
    types = frozenset(str(t) for t in _list(info.get("orderTypes")))
    return _Market(rules, types, str(info.get("status")) == "TRADING")


def _order_type(raw: str) -> OrderType:
    return {
        "MARKET": "market",
        "LIMIT": "limit",
        "STOP_LOSS": "stop_market",
        "STOP_LOSS_LIMIT": "stop_limit",
    }.get(raw, "limit")  # type: ignore[return-value]


def _venue_error(exc: Exception) -> VenueError:
    if isinstance(exc, VenueError):
        return exc
    transient = isinstance(exc, _TRANSIENT) or not isinstance(exc, ccxt.BaseError)
    return VenueError(f"binance {type(exc).__name__}: {_clean(exc)}", transient=transient)


def _clean(exc: Exception) -> str:
    """Kode + pesan Binance saja; teks lain (URL bertanda tangan, header) tidak pernah ikut."""
    text = str(exc)
    code, msg = _CODE.search(text), _MSG.search(text)
    if code or msg:
        return f"{code.group(1) if code else ''} {msg.group(1) if msg else ''}".strip()
    return type(exc).__name__


def _obj(value: object) -> Json:
    return cast("Json", value) if isinstance(value, dict) else {}


def _list(value: object) -> list[object]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return cast("list[object]", value) if isinstance(value, list) else []


def _dec(value: object) -> Decimal:
    if value is None or value == "":
        return _ZERO
    return Decimal(str(value))


def _s(value: Decimal) -> str:
    return format(value.normalize(), "f")
