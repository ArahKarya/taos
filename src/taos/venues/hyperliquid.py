"""Venue Hyperliquid perps (F6L-1, FR-VEN) di atas klien CCXT `hyperliquid`, tanpa float.

Method terpadu CCXT memakai float untuk harga dan qty (aturan #3 melarangnya). Adapter ini
membangun action `exchange` sendiri dengan nilai string dari `Decimal`, lalu memakai CCXT hanya
untuk penandatanganan (`sign_l1_action` dengan kunci API wallet), nonce (`incrementing_nonce`),
transport, rate limit, dan pemetaan error (`private_post_exchange`, `public_post_info`).
Respons dibaca dari field string mentah; float apa pun di payload ditolak.

Aturan yang ditegakkan (docs/specs/F6L-hyperliquid-live.md):
- Harga maks 5 angka penting dan maks `6 - szDecimals` desimal, dibulatkan ke arah aman; qty
  floor ke `10^-szDecimals` (`hyperliquid_codec`).
- Order market = limit IOC di harga agresif (mid ± `slippage_pct`), dibulatkan.
- Leverage: `updateLeverage` isolated sebelum order pembuka; leverage non-bulat ditolak pasti.
- Stop native: order trigger `isMarket: true`, `tpsl: "sl"`, `reduceOnly: true`.
- Idempotensi: cloid deterministik dari `client_order_id`; `place` selalu menanyakan
  `orderStatus` cloid itu lebih dulu, jadi retry setelah error tidak pasti tidak pernah mengirim
  dua kali.
- Hanya penolakan pasti (margin kurang, ukuran/harga tidak valid, aset salah) yang final; error
  jaringan/timeout/5xx dan error tak dikenal = tidak pasti (`VenueError(transient=True)`).
- Pesan error hanya teks Hyperliquid yang sudah disensor; error dibangkitkan di luar blok
  `except` sehingga rantai exception (URL, payload) tidak ikut. Kunci tidak pernah disimpan.
"""

import logging
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Protocol

import ccxt  # pyright: ignore[reportMissingTypeStubs]

from taos.domain.types import Balance, Fill, MarketRules, Side, VenueAck, VenueOrder
from taos.marketdata.hyperliquid_public import (
    _rules,  # pyright: ignore[reportPrivateUsage]
    coin_of,
)
from taos.venues.base import OrderRequest, PerpEvent, VenueCapabilities, VenueError, VenuePosition
from taos.venues.hyperliquid_codec import (
    QUOTE,
    Json,
    clean_error,
    client_id_of,
    cloid_of,
    dec,
    dt_to_ms,
    floor_qty,
    is_certain_rejection,
    is_decimal,
    items,
    ms_to_dt,
    obj,
    round_price,
    symbol_of,
    venue_order,
    wire_decimal,
)

_log = logging.getLogger("taos.venues")
_ZERO = Decimal(0)
_ONE = Decimal(1)
_HUNDRED = Decimal(100)
_PRICE_QUANTUM = Decimal("0.000001")
META_TTL = timedelta(minutes=10)
MIN_CANCEL_DELAY = timedelta(seconds=5)  # batas Hyperliquid untuk scheduleCancel
MAX_LOOKBACK = timedelta(days=30)
FILL_PAGE = 2000  # baris maksimum per respons userFillsByTime
FUNDING_PAGE = 500  # baris maksimum per respons userFunding
MAX_PAGES = 100
_ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")
# Penolakan pasti dari pemetaan error CCXT: order tidak pernah masuk buku.
_REJECTED = (ccxt.InsufficientFunds, ccxt.InvalidOrder, ccxt.BadRequest, ccxt.OperationRejected)
_PERMANENT = (ccxt.AuthenticationError, ccxt.PermissionDenied, ccxt.NotSupported)
_TRIGGERS = {"stop_market": "sl", "stop_limit": "sl", "take_profit_market": "tp"}
_SECRET_ATTRS = ("privateKey", "secret", "apiKey", "password")


class HyperliquidClient(Protocol):
    """Bagian klien `ccxt.hyperliquid` yang dipakai (parameter posisi; tanpa float)."""

    def public_post_info(self, params: Mapping[str, object], /) -> object: ...

    def private_post_exchange(self, params: Mapping[str, object], /) -> object: ...

    def sign_l1_action(
        self, action: object, nonce: object, vault_address: str | None = None, /
    ) -> object: ...

    def incrementing_nonce(self) -> int: ...


@dataclass(frozen=True)
class _Asset:
    index: int
    coin: str
    sz_decimals: int
    max_leverage: Decimal
    delisted: bool
    info: Json


class _Refused(str):
    """Alasan penolakan pasti dari venue (action pasti tidak dijalankan)."""

    __slots__ = ()


def _utcnow() -> datetime:
    return datetime.now(UTC)


class HyperliquidVenue:
    def __init__(
        self,
        name: str,
        client: HyperliquidClient,
        *,
        account_address: str,
        slippage_pct: Decimal,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        if not _ADDRESS.fullmatch(account_address):
            raise ValueError("account_address must be a 0x-prefixed 20-byte hex address")
        if not is_decimal(slippage_pct) or not _ZERO < slippage_pct < _HUNDRED:
            raise ValueError("slippage_pct must be a Decimal between 0 and 100")
        self.name = name
        self._client = client
        self._account = account_address.lower()
        self._slippage = slippage_pct / _HUNDRED
        self._clock = clock
        self._meta: tuple[datetime, dict[str, _Asset]] | None = None
        self._coins: dict[str, str] = {}  # client_order_id -> coin
        self._foreign: dict[str, str] = {}  # cloid -> client_order_id yang tak bisa dibalik
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return f"HyperliquidVenue(name={self.name!r}, account={self._account!r})"

    # --- aturan pasar dan kemampuan -------------------------------------------------------

    def capabilities(self) -> VenueCapabilities:
        return VenueCapabilities(
            native_stop=True, reduce_only_native=True, cancel_on_disconnect=True, perp=True
        )

    def market_rules(self, symbol: str) -> MarketRules:
        asset = self._assets()[coin_of(symbol)]
        try:
            return _rules(symbol, asset.info)
        except (KeyError, TypeError, ValueError) as exc:
            error = VenueError(f"malformed Hyperliquid meta: {type(exc).__name__}", transient=False)
        raise error

    def is_tradable(self, symbol: str) -> bool:
        """Jalur penutupan: False hanya bila aset pasti tidak ada/delisted (pola Binance #60)."""
        try:
            return not self._assets()[coin_of(symbol)].delisted
        except (KeyError, ValueError):
            return False
        except VenueError:
            return True

    def _assets(self) -> dict[str, _Asset]:
        now = self._clock()
        with self._lock:
            cached = self._meta
        if cached is not None and now - cached[0] < META_TTL:
            return cached[1]
        try:
            assets = _parse_meta(self._info({"type": "meta"}))
        except VenueError:
            if cached is None:
                raise
            return cached[1]  # aturan jarang berubah: basi lebih baik daripada tidak ada
        with self._lock:
            self._meta = (now, assets)
        return assets

    # --- akun ------------------------------------------------------------------------------

    def balances(self) -> Mapping[str, Balance]:
        state = obj(self._info({"type": "clearinghouseState", "user": self._account}))
        used = dec(obj(state.get("marginSummary")).get("totalMarginUsed"))
        return {QUOTE: Balance(QUOTE, dec(state.get("withdrawable")), used)}

    def perp_positions(self) -> Mapping[str, VenuePosition]:
        positions: dict[str, VenuePosition] = {}
        for coin, row in self._raw_positions().items():
            symbol = symbol_of(coin)
            leverage = dec(obj(row.get("leverage")).get("value"))
            positions[symbol] = VenuePosition(symbol, dec(row.get("szi")), dec(row.get("entryPx")),
                                              dec(row.get("marginUsed")), leverage)  # fmt: skip
        return positions

    def _raw_positions(self) -> dict[str, Json]:
        state = obj(self._info({"type": "clearinghouseState", "user": self._account}))
        rows = (obj(obj(p).get("position")) for p in items(state.get("assetPositions")))
        return {str(r.get("coin")): r for r in rows if dec(r.get("szi")) != 0}

    # --- order -----------------------------------------------------------------------------

    def place(self, order: OrderRequest) -> VenueAck:
        asset, problem = self._asset_for(order.symbol)
        problem = problem or _static_problem(order, asset)
        if problem is not None or asset is None:
            return _rejected(order, problem or "unknown asset")
        with self._lock:
            self._coins[order.client_order_id] = asset.coin
        existing = self.get_order(order.client_order_id)
        if existing is not None:
            # Sudah pernah dikirim (restart, retry setelah error tidak pasti): jangan kirim lagi.
            _log.warning("order %s already exists at Hyperliquid; not resent",
                         order.client_order_id)  # fmt: skip
            return VenueAck(order.client_order_id, existing.status != "VENUE_REJECTED",
                            existing.status, existing.venue_order_id)  # fmt: skip
        problem = self._ensure_leverage(order, asset)
        if problem is not None:
            return _rejected(order, problem)
        wire = self._wire(order, asset)
        if isinstance(wire, str):
            return _rejected(order, wire)
        outcome = self._send({"type": "order", "orders": [wire], "grouping": "na"})
        if isinstance(outcome, _Refused):
            return _rejected(order, outcome)
        return _order_ack(order, outcome, dec(wire["s"]))

    def _asset_for(self, symbol: str) -> tuple[_Asset | None, str | None]:
        try:
            asset = self._assets().get(coin_of(symbol))
        except ValueError as exc:
            return None, str(exc)
        if asset is None:
            return None, f"unknown Hyperliquid asset for {symbol}"
        if asset.delisted:
            return None, f"{symbol} is delisted on Hyperliquid"
        return asset, None

    def _ensure_leverage(self, order: OrderRequest, asset: _Asset) -> str | None:
        """Leverage isolated dipasang sebelum order pembuka; posisi terbuka harus sudah sama."""
        if order.reduce_only:
            return None
        leverage = order.leverage or _ONE
        position = self._raw_positions().get(asset.coin)
        if position is not None:
            size = dec(position.get("szi"))
            if (size > 0) == (order.side == "sell"):
                return None  # mengurangi posisi: leverage posisi tidak disentuh
            current = obj(position.get("leverage"))
            if current.get("type") != "isolated":
                return f"open {asset.coin} position uses cross margin; isolated is required"
            if dec(current.get("value")) != leverage:
                return (f"leverage {leverage} differs from the open {asset.coin} position "
                        f"({current.get('value')})")  # fmt: skip
            return None
        action: Json = {"type": "updateLeverage", "asset": asset.index, "isCross": False,
                        "leverage": int(leverage)}  # fmt: skip
        outcome = self._send(action, refusal_is_final=True)
        return f"updateLeverage failed: {outcome}" if isinstance(outcome, _Refused) else None

    def _wire(self, order: OrderRequest, asset: _Asset) -> Json | str:
        """Order dalam format kawat (string dari Decimal), atau alasan penolakan pasti."""
        side: Side = order.side
        kind: Json
        try:
            if order.type == "market":
                price = self._aggressive(self._mid(asset.coin), side)
                kind = {"limit": {"tif": "Ioc"}}
            elif order.type == "limit":
                price = order.limit_price or _ZERO
                kind = {"limit": {"tif": "Gtc"}}
            else:
                trigger = round_price(order.trigger_price or _ZERO, asset.sz_decimals, side=side)
                limit = order.limit_price if order.type == "stop_limit" else None
                price = limit or self._aggressive(trigger, side)
                kind = {"trigger": {"isMarket": limit is None, "triggerPx": wire_decimal(trigger),
                                    "tpsl": _TRIGGERS[order.type]}}  # fmt: skip
            px = round_price(price, asset.sz_decimals, side=side)
        except ValueError as exc:
            return str(exc)
        return {
            "a": asset.index, "b": side == "buy", "p": wire_decimal(px),
            "s": wire_decimal(floor_qty(order.qty, asset.sz_decimals)), "r": order.reduce_only,
            "t": kind, "c": cloid_of(order.client_order_id),
        }  # fmt: skip

    def _aggressive(self, reference: Decimal, side: Side) -> Decimal:
        return reference * (_ONE + self._slippage if side == "buy" else _ONE - self._slippage)

    def _mid(self, coin: str) -> Decimal:
        mid = dec(obj(self._info({"type": "allMids"})).get(coin))
        if mid <= 0:
            raise VenueError(f"no Hyperliquid mid price for {coin}", transient=True)
        return mid

    def cancel(self, client_order_id: str) -> VenueAck:
        coin = self._coin_of(client_order_id)
        asset = self._assets().get(coin) if coin is not None else None
        if asset is None:
            return VenueAck(client_order_id, False, "VENUE_REJECTED", None, "unknown order")
        cancel: Json = {"asset": asset.index, "cloid": cloid_of(client_order_id)}
        outcome = self._send({"type": "cancelByCloid", "cancels": [cancel]}, refusal_is_final=True)
        reason = outcome if isinstance(outcome, _Refused) else _status_error(outcome)
        if reason is None:
            return VenueAck(client_order_id, True, "CANCELLED", None)
        current = self.get_order(client_order_id)
        status = current.status if current is not None else "EXPIRED"
        return VenueAck(client_order_id, False, status, None, f"order is no longer open: {reason}")

    def get_order(self, client_order_id: str) -> VenueOrder | None:
        cloid = cloid_of(client_order_id)
        with self._lock:
            if client_id_of(cloid) is None:
                self._foreign[cloid] = client_order_id
        query: Json = {"type": "orderStatus", "user": self._account, "oid": cloid}
        body = obj(self._info(query, missing_ok=True))
        if body.get("status") != "order":
            return None  # {"status": "unknownOid"}: order pasti tidak ada
        entry = obj(body.get("order"))
        row = obj(entry.get("order"))
        with self._lock:
            self._coins[client_order_id] = str(row.get("coin"))
        return venue_order(row, str(entry.get("status")), client_order_id)

    def open_orders(self) -> tuple[VenueOrder, ...]:
        rows = items(self._info({"type": "frontendOpenOrders", "user": self._account}))
        return tuple(venue_order(obj(r), "open", self._cid_label(obj(r))) for r in rows)

    def _coin_of(self, client_order_id: str) -> str | None:
        with self._lock:
            known = self._coins.get(client_order_id)
        if known is not None:
            return known
        found = self.get_order(client_order_id)
        return coin_of(found.symbol) if found is not None else None

    def _cid_for(self, cloid: object) -> str | None:
        found = client_id_of(cloid)
        if found is not None or not isinstance(cloid, str):
            return found
        with self._lock:
            return self._foreign.get(cloid)

    def _cid_label(self, row: Json) -> str:
        """id untuk order terbuka: cid TAOS bila dikenali, jika tidak cloid/oid mentah (luar)."""
        cloid = row.get("cloid")
        return self._cid_for(cloid) or (str(cloid) if cloid else f"hl-oid-{row.get('oid')}")

    # --- dead-man switch (B40) -------------------------------------------------------------

    def schedule_cancel(self, deadline: datetime | None) -> None:
        """Venue membatalkan semua order terbuka pada `deadline` kecuali diperbarui; None = hapus.

        Asumsi: pembatalan terjadwal juga mengenai order trigger (stop proteksi), sehingga F6L-3
        memasang ulang stop dari journal saat startup. Batas venue (tenggat minimum 5 s, jumlah
        pemicu per hari, volume minimum akun) ditolak venue dan dilaporkan sebagai error final.
        """
        action: Json = {"type": "scheduleCancel"}
        if deadline is not None:
            if deadline.tzinfo is None:
                raise ValueError("deadline must be timezone-aware")
            if deadline - self._clock() < MIN_CANCEL_DELAY:
                raise ValueError("deadline must be at least 5 s in the future")
            action["time"] = dt_to_ms(deadline)
        outcome = self._send(action, refusal_is_final=True)
        reason = outcome if isinstance(outcome, _Refused) else _status_error(outcome)
        if reason is not None:
            raise VenueError(f"hyperliquid refused scheduleCancel: {reason}", transient=False)

    # --- fill dan event perps --------------------------------------------------------------

    def fetch_fills(self, since: datetime) -> tuple[Fill, ...]:
        fills: list[Fill] = []
        for row in self._fill_rows(since):
            fill = self._fill(row)
            if fill is not None:
                fills.append(fill)
        return tuple(sorted(fills, key=lambda f: (f.at, f.venue_fill_id)))

    def _fill(self, row: Json) -> Fill | None:
        if self._own_liquidation(row):
            return None  # dilaporkan sebagai PerpEvent, bukan fill order TAOS
        cid = self._cid_for(row.get("cloid"))
        if cid is None:
            return None  # order di luar TAOS: rekonsiliasi yang melaporkannya
        fee = dec(row.get("fee"))
        if fee < 0:
            _log.warning("hyperliquid fill %s has a rebate %s; recorded as 0 fee", row.get("tid"),
                         fee)  # fmt: skip
            fee = _ZERO
        return Fill(
            self.name, _fill_id(row), cid, symbol_of(str(row.get("coin"))),
            "buy" if row.get("side") == "B" else "sell", dec(row.get("sz")), dec(row.get("px")),
            fee, str(row.get("feeToken") or QUOTE), ms_to_dt(row.get("time")),
        )  # fmt: skip

    def fetch_perp_events(self, since: datetime) -> tuple[PerpEvent, ...]:
        events = [self._funding(r) for r in self._paged("userFunding", since, FUNDING_PAGE)]
        liquidations: dict[str, list[Json]] = {}
        for row in self._fill_rows(since):
            if self._own_liquidation(row):
                key = f"{row.get('coin')}:{row.get('hash')}"
                liquidations.setdefault(key, []).append(row)
        events.extend(self._liquidation(key, rows) for key, rows in liquidations.items())
        return tuple(sorted((e for e in events if e is not None), key=lambda e: (e.at, e.id)))

    def _funding(self, row: Json) -> PerpEvent | None:
        delta = obj(row.get("delta"))
        if delta.get("type") != "funding":
            return None
        coin, at = str(delta.get("coin")), ms_to_dt(row.get("time"))
        size, amount = dec(delta.get("szi")), dec(delta.get("usdc"))
        rate = dec(delta.get("fundingRate"))
        # Harga oracle tidak dikirim; pendekatan dari pembayaran = qty x harga x rate.
        price = abs(amount / (size * rate)).quantize(_PRICE_QUANTUM) if size and rate else _ZERO
        return PerpEvent(f"funding:{coin}:{row.get('time')}", self.name, symbol_of(coin),
                         "funding", size, price.normalize(), amount, at.strftime("%Y-%m-%dT%H"),
                         at)  # fmt: skip

    def _liquidation(self, key: str, rows: list[Json]) -> PerpEvent:
        """Satu likuidasi bisa terisi dalam beberapa fill (hash transaksi sama): digabung."""
        rows = sorted(rows, key=lambda r: (dec(r.get("time")), dec(r.get("tid"))))
        size = sum((dec(r.get("sz")) for r in rows), _ZERO)
        notional = sum((dec(r.get("px")) * dec(r.get("sz")) for r in rows), _ZERO)
        price = (notional / size).quantize(_PRICE_QUANTUM).normalize() if size else _ZERO
        at = ms_to_dt(rows[0].get("time"))
        # Sisa margin yang dikembalikan tidak dilaporkan per fill; dicatat 0 (konservatif).
        return PerpEvent(f"liquidation:{key}", self.name, symbol_of(str(rows[0].get("coin"))),
                         "liquidation", dec(rows[0].get("startPosition")), price, _ZERO,
                         at.isoformat(), at)  # fmt: skip

    def _own_liquidation(self, row: Json) -> bool:
        liquidation = obj(row.get("liquidation"))
        return str(liquidation.get("liquidatedUser", "")).lower() == self._account

    def _fill_rows(self, since: datetime) -> list[Json]:
        return self._paged("userFillsByTime", since, FILL_PAGE)

    def _paged(self, kind: str, since: datetime, page: int) -> list[Json]:
        """Baris berurutan waktu sejak `since`; halaman penuh berlanjut dari waktu baris terakhir
        (baris di milidetik yang sama diambil ulang lalu disaring lewat kunci stabil)."""
        now = self._clock()
        cursor, end = dt_to_ms(max(since, now - MAX_LOOKBACK)), dt_to_ms(now)
        seen: dict[str, Json] = {}
        for _ in range(MAX_PAGES):
            query: Json = {"type": kind, "user": self._account, "startTime": cursor, "endTime": end}
            rows = [obj(r) for r in items(self._info(query))]
            for row in rows:
                seen.setdefault(_row_key(kind, row), row)
            if len(rows) < page:
                return list(seen.values())
            last = max(int(dec(r.get("time"))) for r in rows)
            cursor = last if last > cursor else last + 1
        _log.warning("hyperliquid %s paging stopped after %d pages", kind, MAX_PAGES)
        return list(seen.values())

    # --- transport -------------------------------------------------------------------------

    def _info(self, payload: Json, *, missing_ok: bool = False) -> object:
        error: VenueError
        try:
            return self._client.public_post_info(payload)
        except ccxt.OrderNotFound as exc:
            if missing_ok:
                return {"status": "unknownOid"}
            error = self._error(exc)
        except Exception as exc:
            error = self._error(exc)
        raise error  # di luar blok except: rantai exception tidak ikut

    def _send(self, action: Json, *, refusal_is_final: bool = False) -> Json | _Refused:
        """Respons action, atau alasan penolakan pasti. Lainnya -> VenueError (tidak pasti)."""
        error: VenueError
        try:
            nonce = self._client.incrementing_nonce()
            signature = self._client.sign_l1_action(action, nonce, None)
            request: Json = {"action": action, "nonce": nonce, "signature": signature}
            body = obj(self._client.private_post_exchange(request))
        except ccxt.OrderNotFound as exc:
            # Untuk order baru ini bukan penolakan; untuk cancel berarti order sudah tidak ada.
            if refusal_is_final:
                return _Refused(self._clean(exc))
            error = self._error(exc)
        except _REJECTED as exc:
            return _Refused(self._clean(exc))
        except ccxt.ExchangeError as exc:
            reason = self._clean(exc)
            if refusal_is_final or is_certain_rejection(reason):
                return _Refused(reason)
            error = self._error(exc)
        except Exception as exc:
            error = self._error(exc)
        else:
            return _top_level(body, refusal_is_final=refusal_is_final)
        raise error

    def _error(self, exc: Exception) -> VenueError:
        if isinstance(exc, VenueError):
            return exc
        permanent = isinstance(exc, _PERMANENT)
        message = f"hyperliquid {type(exc).__name__}: {self._clean(exc)}"
        return VenueError(message, transient=not permanent)

    def _clean(self, exc: Exception) -> str:
        return clean_error(exc, secrets=self._secrets())

    def _secrets(self) -> tuple[str, ...]:
        """Kunci dibaca dari klien hanya untuk disensor; venue tidak pernah menyimpannya."""
        values = (getattr(self._client, attr, None) for attr in _SECRET_ATTRS)
        return tuple(v for v in values if isinstance(v, str) and v)


# --- bantu tingkat modul -----------------------------------------------------------------


def _parse_meta(body: object) -> dict[str, _Asset]:
    assets: dict[str, _Asset] = {}
    for index, raw in enumerate(items(obj(body).get("universe"))):
        row = obj(raw)
        coin = str(row.get("name", "")).upper()
        decimals, leverage = int(dec(row.get("szDecimals"))), dec(row.get("maxLeverage"))
        assets[coin] = _Asset(index, coin, decimals, leverage, bool(row.get("isDelisted")), row)
    if not assets:
        raise VenueError("hyperliquid meta has no assets", transient=True)
    return assets


def _static_problem(order: OrderRequest, asset: _Asset | None) -> str | None:
    """Penolakan pasti yang bisa diputuskan tanpa jaringan (sebelum apa pun dikirim)."""
    if asset is None:
        return None
    if floor_qty(order.qty, asset.sz_decimals) <= 0:
        return f"qty {order.qty} is below one lot (10^-{asset.sz_decimals})"
    if order.type in _TRIGGERS and not order.reduce_only:
        return f"{order.type} orders must be reduce_only on Hyperliquid (protective only)"
    missing = (order.type in _TRIGGERS and order.trigger_price is None) or (
        order.type in {"limit", "stop_limit"} and order.limit_price is None
    )
    if missing:
        return f"{order.type} order is missing its price"
    return None if order.reduce_only else _leverage_problem(order.leverage or _ONE, asset)


def _leverage_problem(leverage: Decimal, asset: _Asset) -> str | None:
    if leverage != leverage.to_integral_value():
        return f"leverage {leverage} is not an integer; Hyperliquid accepts integer leverage only"
    if not _ONE <= leverage <= asset.max_leverage:
        return f"leverage {leverage} outside the venue limit 1..{asset.max_leverage}"
    return None


def _top_level(body: Json, *, refusal_is_final: bool) -> Json | _Refused:
    if body.get("status") == "ok":
        return body
    reason = str(body.get("response", "unknown error"))[:200]
    if refusal_is_final or is_certain_rejection(reason):
        return _Refused(reason)
    raise VenueError(f"hyperliquid action failed: {reason}", transient=True)


def _statuses(body: Json) -> list[object]:
    return items(obj(obj(body.get("response")).get("data")).get("statuses"))


def _status_error(body: Json) -> str | None:
    for status in _statuses(body):
        error = obj(status).get("error")
        if error is not None:
            return str(error)[:200]
    return None


def _order_ack(order: OrderRequest, body: Json, size: Decimal) -> VenueAck:
    statuses = _statuses(body)
    first = statuses[0] if statuses else None
    cid = order.client_order_id
    if isinstance(first, str):  # "waitingForFill" / "waitingForTrigger"
        return VenueAck(cid, True, "SUBMITTED", None)
    entry = obj(first)
    error = entry.get("error")
    if error is not None:
        if is_certain_rejection(str(error)):
            return _rejected(order, str(error)[:200])
        raise VenueError(f"hyperliquid order status unclear: {str(error)[:200]}", transient=True)
    if "resting" in entry:
        return VenueAck(cid, True, "SUBMITTED", str(obj(entry["resting"]).get("oid", "")))
    if "filled" in entry:
        filled = obj(entry["filled"])
        # IOC (market) yang terisi sebagian: sisanya dibatalkan venue.
        complete = dec(filled.get("totalSz")) >= size or order.type != "market"
        status = "FILLED" if complete else "EXPIRED"
        return VenueAck(cid, True, status, str(filled.get("oid", "")))
    # Bentuk balasan tak dikenal: tidak pasti, OMS menanyakan lewat cloid.
    raise VenueError("hyperliquid returned an unknown order reply", transient=True)


def _rejected(order: OrderRequest, reason: str) -> VenueAck:
    _log.warning("hyperliquid rejected %s: %s", order.client_order_id, reason)
    return VenueAck(order.client_order_id, False, "VENUE_REJECTED", None, reason)


def _fill_id(row: Json) -> str:
    # tid dimiliki kedua sisi trade; oid membuatnya unik per sisi akun ini.
    return f"{row.get('tid')}:{row.get('oid')}"


def _row_key(kind: str, row: Json) -> str:
    if kind == "userFunding":
        return f"{obj(row.get('delta')).get('coin')}:{row.get('time')}"
    return _fill_id(row)
