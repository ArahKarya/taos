"""Venue Binance spot (FR-VEN, F3-1) di atas endpoint mentah CCXT.

Method terpadu CCXT memakai float untuk harga dan qty; aturan proyek melarang float untuk uang.
Karena itu adapter ini memanggil endpoint REST Binance lewat method implisit CCXT
(`private_post_order` dan seterusnya) dengan nilai string, dan membaca respons string menjadi
`Decimal`. CCXT tetap dipakai untuk penandatanganan, rate limit, dan pemetaan error.

Aturan yang ditegakkan (termasuk dari review #60):
- Hanya penolakan yang PASTI (saldo kurang, order/filter tidak valid, simbol salah) yang final.
  Error lain, termasuk "status eksekusi tidak diketahui" (-1006/-1000), dianggap tidak pasti
  sehingga OMS menanyakan order lewat `client_order_id`, tidak pernah menganggapnya ditolak.
- Idempotensi: Binance hanya menolak `newClientOrderId` ganda di antara order yang MASIH terbuka;
  order market yang sudah terisi bisa dikirim ulang dengan id yang sama dan tereksekusi lagi
  (ditemukan di uji testnet). Karena itu `place` selalu menanyakan id itu ke venue lebih dulu.
- Timestamp ditolak (-1021): jam disinkronkan ulang lalu dicoba sekali (order pasti tidak diproses).
- ID fill = `<simbol>:<id>` (id trade Binance hanya unik per simbol); fill dibaca per jendela
  24 jam dengan paginasi; error sementara saat memetakan fill diteruskan agar sync diulang.
- Aturan pasar di-cache dengan TTL; status perdagangan basi = tidak bisa ditradingkan.
- Stop proteksi: `STOP_LOSS` bila diizinkan simbol, jika tidak `STOP_LOSS_LIMIT` dengan harga limit
  di bawah trigger sebesar `stop_limit_buffer_pct`. Simbol tanpa keduanya = dijaga stop guardian.
- Pesan error hanya kode + pesan Binance; URL bertanda tangan tidak pernah ikut, termasuk lewat
  rantai exception (error dibangkitkan di luar blok `except`).
"""

import json
import logging
import re
import threading
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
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
from taos.venues.base import (
    OrderRequest,
    PartialFillsError,
    VenueBackoffError,
    VenueCapabilities,
    VenueError,
)

_log = logging.getLogger("taos.venues")
_ZERO = Decimal(0)
_HUNDRED = Decimal(100)
_STOP_TYPES = frozenset({"STOP_LOSS", "STOP_LOSS_LIMIT"})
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
# Penolakan pasti: order tidak pernah sampai ke matching engine.
_REJECTED = (ccxt.InsufficientFunds, ccxt.BadRequest, ccxt.OperationRejected, ccxt.InvalidOrder)
_PERMANENT = (ccxt.AuthenticationError, ccxt.NotSupported)
MARKET_TTL = timedelta(minutes=10)
STALE_STATUS_OK = timedelta(hours=1)
# Jeda setelah batas laju (review #64, H1). 429 = peringatan; 418 = IP diblokir sementara, dan
# menembak terus selama blokir memperpanjangnya. Selama jeda tidak ada request yang dikirim.
RATE_LIMIT_BACKOFF = timedelta(seconds=30)
IP_BAN_BACKOFF = timedelta(seconds=120)
_LIMITED = (ccxt.RateLimitExceeded, ccxt.DDoSProtection)  # bukan subkelas satu sama lain
FILL_OVERLAP = timedelta(minutes=2)
FILL_WINDOW = timedelta(hours=24)  # batas Binance untuk startTime..endTime myTrades
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MAX_FILL_LOOKBACK = timedelta(days=30)
PAGE = 1000
_CODE = re.compile(r'"code"\s*:\s*(-?\d+)')
_MSG = re.compile(r'"msg"\s*:\s*"([^"]{0,200})"')

Json = dict[str, object]


class RawBinance(Protocol):
    """Endpoint REST Binance spot yang dipakai (method implisit CCXT, parameter string)."""

    def public_get_exchangeinfo(self, params: Mapping[str, object]) -> object: ...

    def public_get_time(self, params: Mapping[str, object]) -> object: ...

    def private_get_account(self, params: Mapping[str, object]) -> object: ...

    def private_post_order(self, params: Mapping[str, object]) -> object: ...

    def private_delete_order(self, params: Mapping[str, object]) -> object: ...

    def private_get_order(self, params: Mapping[str, object]) -> object: ...

    def private_get_openorders(self, params: Mapping[str, object]) -> object: ...

    def private_get_mytrades(self, params: Mapping[str, object]) -> object: ...

    def sapi_get_account_apirestrictions(self, params: Mapping[str, object]) -> object: ...

    def load_time_difference(self) -> object: ...


@dataclass(frozen=True)
class _Market:
    rules: MarketRules
    order_types: frozenset[str]
    trading: bool
    loaded_at: datetime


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
        self._known: dict[str, str] = {}  # cid -> simbol
        self._order_cids: dict[str, str | None] = {}  # "<simbol>:<orderId>" -> cid; None = luar
        self._scanned: dict[str, datetime] = {}  # simbol -> akhir pemindaian fill yang sukses
        self._lock = threading.Lock()
        self._backoff_until: datetime | None = None
        self._banned = False  # 418: semua request ditahan; 429: hanya polling
        self._local = threading.local()  # penanda per thread: request kritis (order, cancel)

    # --- aturan pasar dan kemampuan -------------------------------------------------------

    def capabilities(self) -> VenueCapabilities:
        # Satu simbol tanpa tipe stop, atau aturan yang tak terbaca, membuat seluruh venue dijaga
        # stop guardian (fail-safe, review #60); pemanggil OMS tidak pernah melihat exception.
        try:
            native = all(self._market(s).order_types & _STOP_TYPES for s in self._symbols)
        except (VenueError, KeyError) as exc:
            _log.warning("market rules unavailable (%s); stop guardian takes over", exc)
            native = False
        return VenueCapabilities(native_stop=native)

    def market_rules(self, symbol: str) -> MarketRules:
        return self._market(symbol).rules

    def is_tradable(self, symbol: str) -> bool:
        """Hanya dipakai jalur PENUTUPAN (OMS.close_position): False hanya bila data yang cukup
        baru menyatakan simbol tidak TRADING. Tanpa data, penutupan tetap dicoba; jual yang
        ditolak venue tidak berbahaya, sedangkan exit darurat yang dilewati berbahaya (#60)."""
        try:
            return self._market(symbol).trading
        except (KeyError, LookupError):
            return False  # simbol memang tidak ada
        except VenueError:
            with self._lock:
                cached = self._markets.get(symbol)
            if cached is not None and self._clock() - cached.loaded_at < STALE_STATUS_OK:
                return cached.trading
            return True

    def stop_types(self, symbol: str) -> frozenset[str]:
        """Tipe stop yang diizinkan simbol (untuk `taos doctor`)."""
        return self._market(symbol).order_types & _STOP_TYPES

    def _market(self, symbol: str) -> _Market:
        with self._lock:
            cached = self._markets.get(symbol)
        if cached is not None and self._clock() - cached.loaded_at < MARKET_TTL:
            return cached
        try:
            market = self._load_market(symbol)
        except (VenueError, KeyError):
            if cached is None:
                raise
            return cached  # aturan jarang berubah: aturan basi lebih baik daripada tidak ada
        with self._lock:
            self._markets[symbol] = market
        return market

    def _load_market(self, symbol: str) -> _Market:
        error: VenueError | None = None
        body: object = {}
        try:
            body = self._client.public_get_exchangeinfo({"symbol": to_venue_symbol(symbol)})
        except ccxt.BadSymbol:
            body = {}  # simbol memang tidak ada di Binance
        except Exception as exc:
            error = _venue_error(exc)
        if error is not None:
            raise error
        symbols = _list(_obj(body).get("symbols"))
        if not symbols:
            raise KeyError(symbol)
        return _parse_market(symbol, _obj(symbols[0]), self._clock())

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
        """FR-VEN-06: True/False dari pembatasan kunci API; None hanya bila venue tak mendukung
        pemeriksaan (testnet). Error jaringan/kunci diteruskan, bukan dianggap "tak bisa dicek"."""
        try:
            body = self._client.sapi_get_account_apirestrictions({})
        except ccxt.NotSupported:
            return None
        except Exception as exc:
            error = _venue_error(exc)
        else:
            value = _obj(body).get("enableWithdrawals")
            return value if isinstance(value, bool) else None
        raise error

    # --- order -----------------------------------------------------------------------------

    def place(self, order: OrderRequest) -> VenueAck:
        with self._critical():
            return self._place(order)

    def _place(self, order: OrderRequest) -> VenueAck:
        params = self._order_params(order)
        if isinstance(params, VenueAck):
            return params
        with self._lock:
            self._known[order.client_order_id] = order.symbol
        existing = self.get_order(order.client_order_id)
        if existing is not None:
            # Sudah pernah dikirim (restart, retry pemanggil): jangan pernah eksekusi dua kali.
            _log.warning("order %s already exists at Binance; not resent", order.client_order_id)
            return VenueAck(order.client_order_id, existing.status != "VENUE_REJECTED",
                            existing.status, existing.venue_order_id)  # fmt: skip
        outcome = self._post(params)
        if isinstance(outcome, str):
            return self._rejected(order, outcome)
        venue_id = str(outcome.get("orderId", ""))
        with self._lock:
            self._order_cids[f"{order.symbol}:{venue_id}"] = order.client_order_id
        status = _status(outcome.get("status"), after_write=True)
        accepted = status != "VENUE_REJECTED"
        return VenueAck(order.client_order_id, accepted, status, venue_id if accepted else None)

    def _post(self, params: Mapping[str, object]) -> Json | str:
        """Respons order, atau alasan penolakan pasti. Error lain -> VenueError (tidak pasti)."""
        self._check_backoff()
        for attempt in range(2):
            try:
                return _obj(self._client.private_post_order(params))
            except _LIMITED as exc:
                error = self._limited(exc)
            except ccxt.OrderNotFound as exc:
                error = _venue_error(exc)  # bukan penolakan order baru: tidak pasti
            except _REJECTED as exc:
                return _clean(exc)
            except ccxt.InvalidNonce as exc:
                # -1021: timestamp ditolak sebelum diproses, jadi aman diulang setelah sinkron jam.
                if attempt == 0 and self._resync():
                    continue
                error = _venue_error(exc)
            except Exception as exc:
                error = _venue_error(exc)
            raise error  # di luar blok except: rantai exception (URL bertanda tangan) tidak ikut
        raise VenueError("binance clock sync did not help", transient=True)

    def _rejected(self, order: OrderRequest, reason: str) -> VenueAck:
        if "duplicate" in reason.lower():
            existing = self.get_order(order.client_order_id)
            if existing is not None:
                return VenueAck(order.client_order_id, True, existing.status,
                                existing.venue_order_id)  # fmt: skip
        _log.warning("binance rejected %s: %s", order.client_order_id, reason)
        return VenueAck(order.client_order_id, False, "VENUE_REJECTED", None, reason)

    def _order_params(self, order: OrderRequest) -> dict[str, object] | VenueAck:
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
            return self._stop_params(order, params)
        return VenueAck(order.client_order_id, False, "VENUE_REJECTED", None,
                        f"order type {order.type} is not supported on Binance spot")  # fmt: skip

    def _stop_params(
        self, order: OrderRequest, params: dict[str, object]
    ) -> dict[str, object] | VenueAck:
        assert order.trigger_price is not None  # noqa: S101 - dicek pemanggil
        market = self._market(order.symbol)
        params["stopPrice"] = _s(order.trigger_price)
        if "STOP_LOSS" in market.order_types:
            params["type"] = "STOP_LOSS"
            return params
        if "STOP_LOSS_LIMIT" in market.order_types:
            # Limit di sisi yang menjamin eksekusi wajar setelah trigger; gap lebih dalam dari
            # buffer membuat stop tidak terisi, dan rekonsiliasi/guardian yang menanganinya (F3-3).
            factor = 1 - self._buffer if order.side == "sell" else 1 + self._buffer
            limit = round_price(
                order.trigger_price * factor, market.rules.tick_size, side=order.side
            )
            params.update(type="STOP_LOSS_LIMIT", timeInForce="GTC", price=_s(limit))
            return params
        return VenueAck(order.client_order_id, False, "VENUE_REJECTED", None,
                        f"{order.symbol} allows no stop order type")  # fmt: skip

    def cancel(self, client_order_id: str) -> VenueAck:
        with self._critical():
            return self._cancel(client_order_id)

    def _cancel(self, client_order_id: str) -> VenueAck:
        symbol = self._symbol_of(client_order_id)
        if symbol is None:
            return VenueAck(client_order_id, False, "VENUE_REJECTED", None, "unknown order")
        params = {"symbol": to_venue_symbol(symbol), "origClientOrderId": client_order_id}
        body = self._optional(self._client.private_delete_order, params)
        if body is None:
            current = self.get_order(client_order_id)
            status = current.status if current else "EXPIRED"
            return VenueAck(client_order_id, False, status, None, "order is no longer open")
        return VenueAck(
            client_order_id,
            True,
            _status(body.get("status"), after_write=True),
            str(body.get("orderId", "")),
        )

    def get_order(self, client_order_id: str) -> VenueOrder | None:
        for symbol in self._candidates(client_order_id):
            body = self._lookup(
                {"symbol": to_venue_symbol(symbol), "origClientOrderId": client_order_id}
            )
            if body is None:
                continue
            with self._lock:
                self._known[client_order_id] = symbol
                self._order_cids[f"{symbol}:{body.get('orderId')}"] = client_order_id
            return self._venue_order(symbol, body)
        return None

    def _lookup(self, params: Json) -> Json | None:
        """GET /order: None hanya bila order pasti tidak ada; error lain diteruskan."""
        return self._optional(self._client.private_get_order, params)

    def _optional(
        self, method: Callable[[Mapping[str, object]], object], params: Mapping[str, object]
    ) -> Json | None:
        """Seperti `_call` (termasuk sinkron jam pada -1021), tetapi OrderNotFound -> None."""
        try:
            return _obj(self._call(method, params, missing_ok=True))
        except _OrderMissingError:
            return None

    def open_orders(self) -> tuple[VenueOrder, ...]:
        orders: list[VenueOrder] = []
        for symbol in self._symbols:
            body = self._call(
                self._client.private_get_openorders, {"symbol": to_venue_symbol(symbol)}
            )
            orders.extend(self._venue_order(symbol, _obj(row)) for row in _list(body))
        return tuple(orders)

    # --- fill ------------------------------------------------------------------------------

    def fetch_fills(self, since: datetime) -> tuple[Fill, ...]:
        """Fill per simbol dari kursor pemindaian terakhir (bukan memindai ulang sejak `since`
        setiap sync), dengan isolasi per simbol: satu simbol yang error tidak menahan yang lain."""
        now = self._clock()
        fills: list[Fill] = []
        errors: list[VenueError] = []
        for symbol in self._symbols:
            start = self._scan_start(symbol, since, now)
            try:
                fills.extend(self._fills_for(symbol, start, now))
            except VenueError as exc:
                _log.warning("fills for %s unavailable: %s", symbol, exc)
                errors.append(exc)
                with self._lock:  # dipindai ulang dari titik yang sama di sync berikutnya
                    self._scanned.setdefault(symbol, start)
                continue
            with self._lock:
                self._scanned[symbol] = now
        ordered = tuple(sorted(fills, key=lambda f: (f.at, f.venue_fill_id)))
        if errors and len(errors) == len(self._symbols):
            raise errors[0]
        if errors:
            raise PartialFillsError(f"{len(errors)} symbol(s) failed: {errors[0]}", fills=ordered)
        return ordered

    def _scan_start(self, symbol: str, since: datetime, now: datetime) -> datetime:
        with self._lock:
            cursor = self._scanned.get(symbol)
        # Kursor per simbol menang atas `since` journal: simbol yang gagal dipindai ulang dari
        # titiknya sendiri walau simbol lain sudah memajukan fill terakhir di journal.
        start = since if cursor is None else cursor - FILL_OVERLAP
        floor = now - MAX_FILL_LOOKBACK
        if start < floor:
            if cursor is None and since.year > 2000:  # since nyata (ada fill), bukan epoch awal
                _log.warning("fills before %s are not fetched (lookback cap)", floor.isoformat())
            start = floor
        return start

    def _fills_for(self, symbol: str, start: datetime, end: datetime) -> list[Fill]:
        """Jendela 24 jam (batas Binance). Halaman penuh berlanjut dari waktu trade terakhir
        (bukan +1 ms: satu order market bisa menghasilkan banyak trade di milidetik yang sama);
        duplikat disaring lewat id trade."""
        seen: dict[str, Fill] = {}
        window_start = start
        while window_start < end:
            window_end = min(window_start + FILL_WINDOW, end)
            self._window(symbol, _ms(window_start), _ms(window_end), seen)
            window_start = window_end
        return list(seen.values())

    def _window(self, symbol: str, start_ms: int, end_ms: int, seen: dict[str, Fill]) -> None:
        cursor = start_ms
        venue_symbol = to_venue_symbol(symbol)
        while True:
            params: Json = {
                "symbol": venue_symbol, "startTime": str(cursor), "endTime": str(end_ms),
                "limit": str(PAGE),
            }  # fmt: skip
            rows = [_obj(r) for r in _list(self._call(self._client.private_get_mytrades, params))]
            self._collect(symbol, rows, seen)
            if len(rows) < PAGE:
                return
            last = int(str(rows[-1].get("time", cursor)))
            if last <= cursor:
                # Satu halaman penuh di milidetik yang sama: lanjut dengan fromId tanpa batas waktu.
                self._by_id(symbol, rows, end_ms, seen)
                return
            cursor = last

    def _by_id(self, symbol: str, rows: list[Json], end_ms: int, seen: dict[str, Fill]) -> None:
        last_id = int(str(rows[-1].get("id", "0")))
        while True:
            params: Json = {
                "symbol": to_venue_symbol(symbol), "fromId": str(last_id + 1), "limit": str(PAGE),
            }  # fmt: skip
            page = [_obj(r) for r in _list(self._call(self._client.private_get_mytrades, params))]
            inside = [r for r in page if int(str(r.get("time", "0"))) <= end_ms]
            self._collect(symbol, inside, seen)
            if len(page) < PAGE or len(inside) < len(page):
                return
            last_id = int(str(page[-1].get("id", last_id)))

    def _collect(self, symbol: str, rows: list[Json], seen: dict[str, Fill]) -> None:
        for row in rows:
            fill = self._fill(symbol, row)
            if fill is not None:
                seen[fill.venue_fill_id] = fill

    def _fill(self, symbol: str, row: Json) -> Fill | None:
        cid = self._cid_for(symbol, str(row.get("orderId", "")))
        if cid is None:
            return None  # trade di luar TAOS: rekonsiliasi yang melaporkannya, bukan diadopsi
        side: Side = "buy" if row.get("isBuyer") else "sell"
        at = datetime.fromtimestamp(int(str(row.get("time", "0"))) / 1000, tz=UTC)
        return Fill(
            self.name, f"{to_venue_symbol(symbol)}:{row.get('id')}", cid, symbol, side,
            _dec(row.get("qty")), _dec(row.get("price")), _dec(row.get("commission")),
            str(row.get("commissionAsset", "")), at,
        )  # fmt: skip

    def _cid_for(self, symbol: str, order_id: str) -> str | None:
        key = f"{symbol}:{order_id}"
        with self._lock:
            if key in self._order_cids:
                return self._order_cids[key]
        # Error sementara diteruskan (review #60): fill tidak boleh dibuang diam-diam.
        body = self._lookup({"symbol": to_venue_symbol(symbol), "orderId": order_id}) or {}
        found = str(body.get("clientOrderId", ""))
        cid = found if found.startswith("taos-") else None
        with self._lock:
            self._order_cids[key] = cid  # termasuk hasil negatif: order luar tidak ditanya ulang
        return cid

    # --- bantu -----------------------------------------------------------------------------

    def _venue_order(self, symbol: str, row: Json) -> VenueOrder:
        stop = _dec(row.get("stopPrice"))
        limit = _dec(row.get("price"))
        return VenueOrder(
            client_order_id=str(row.get("clientOrderId", "")),
            venue_order_id=str(row.get("orderId", "")),
            symbol=symbol,
            side="buy" if str(row.get("side")).upper() == "BUY" else "sell",
            type=_order_type(str(row.get("type", ""))),
            qty=_dec(row.get("origQty")),
            filled_qty=_dec(row.get("executedQty")),
            status=_status(row.get("status")),
            limit_price=limit if limit > 0 else None,
            trigger_price=stop if stop > 0 else None,
        )

    def _symbol_of(self, client_order_id: str) -> str | None:
        with self._lock:
            known = self._known.get(client_order_id)
        if known is not None:
            return known
        found = self.get_order(client_order_id)
        return found.symbol if found else None

    def _candidates(self, client_order_id: str) -> tuple[str, ...]:
        with self._lock:
            known = self._known.get(client_order_id)
        # Setelah restart simbol order belum diketahui: tanyakan per simbol allowlist (sedikit).
        return (known,) if known else self._symbols

    def sync_clock(self) -> None:
        """Selisih jam dengan server Binance (dipanggil saat runtime start dan oleh doctor).

        Method implisit CCXT tidak menyinkronkan jam sendiri (hanya `fetch_markets` yang
        melakukannya), jadi tanpa ini setiap order dari Pi yang jamnya melenceng ditolak -1021.
        """
        if not self._resync():
            raise VenueError("cannot read Binance server time", transient=True)

    def server_time(self) -> datetime:
        """`GET /api/v3/time` (PRD 8.3 butir 5); tunduk pada jeda batas laju seperti polling."""
        body = _obj(self._call(self._client.public_get_time, {}))
        raw = str(body.get("serverTime", ""))
        # ASCII saja: `str.isdigit` juga menerima digit non-ASCII yang tetap dibaca `int()`.
        if not (raw.isascii() and raw.isdigit()) or int(raw) <= 0:
            raise VenueError("binance server time missing from response", transient=True)
        # Tanpa float: milidetik tepat (review B15 L4).
        return _EPOCH + timedelta(milliseconds=int(raw))

    def _resync(self) -> bool:
        try:
            self._client.load_time_difference()
        except Exception:
            return False
        return True

    def _call(
        self,
        method: Callable[[Mapping[str, object]], object],
        params: Mapping[str, object],
        *,
        missing_ok: bool = False,
    ) -> object:
        self._check_backoff()
        for attempt in range(2):
            try:
                return method(params)
            except _LIMITED as exc:
                error = self._limited(exc)
            except ccxt.OrderNotFound as exc:
                error = _OrderMissingError() if missing_ok else _venue_error(exc)
            except ccxt.InvalidNonce as exc:
                if attempt == 0 and self._resync():
                    continue
                error = _venue_error(exc)
            except Exception as exc:
                error = _venue_error(exc)
            raise error
        raise VenueError("binance clock sync did not help", transient=True)

    @contextmanager
    def _critical(self) -> Generator[None]:
        """Order dan cancel (juga pemeriksaan get_order di dalamnya) tetap jalan saat 429."""
        previous = getattr(self._local, "critical", False)
        self._local.critical = True
        try:
            yield
        finally:
            self._local.critical = previous

    def _check_backoff(self) -> None:
        """Jeda batas laju (review #64): 429 menahan polling saja, 418 menahan semuanya.

        Penutupan, stop, dan cancel tidak boleh tertahan oleh 429 (peringatan): kalau tertahan,
        guardian gagal menutup dan kill switch aktif tanpa alasan.
        """
        until = self._backoff_until
        if until is None:
            return
        left = until - self._clock()
        if left <= timedelta(0):
            self._backoff_until, self._banned = None, False
            return
        if self._banned or not getattr(self._local, "critical", False):
            raise VenueBackoffError(
                f"binance rate limited; backing off {int(left.total_seconds())}s"
            )

    def _limited(self, exc: Exception) -> VenueError:
        banned = not isinstance(exc, ccxt.RateLimitExceeded)
        wait = IP_BAN_BACKOFF if banned else RATE_LIMIT_BACKOFF
        self._banned = self._banned or banned
        self._backoff_until = self._clock() + wait
        _log.error("binance rate limit hit; pausing requests for %ss", int(wait.total_seconds()))
        return _venue_error(exc)


class _OrderMissingError(Exception):
    """Penanda internal: order pasti tidak ada di venue."""


def _parse_market(symbol: str, info: Json, now: datetime) -> _Market:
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
    return _Market(rules, types, str(info.get("status")) == "TRADING", now)


def _status(raw: object, *, after_write: bool = False) -> OrderStatus:
    status = _STATUS.get(str(raw))
    if status is None and after_write:
        # POST/DELETE sudah diterima venue: anggap aktif lalu diverifikasi lewat get_order;
        # raise di sini membuat order SUBMITTING selamanya dan bisa memicu stop ganda.
        _log.warning("binance returned unknown order status %r after a write", raw)
        return "SUBMITTED"
    if status is None:
        # Status tak dikenal tidak boleh tampak "hidup dan sehat" (review #60): tidak pasti.
        raise VenueError(f"binance returned unknown order status {raw!r}", transient=True)
    return status


def _order_type(raw: str) -> OrderType:
    # TAOS hanya mengirim stop_market; STOP_LOSS_LIMIT adalah cara Binance menjalankannya.
    return {
        "MARKET": "market",
        "LIMIT": "limit",
        "STOP_LOSS": "stop_market",
        "STOP_LOSS_LIMIT": "stop_market",
    }.get(raw, "limit")  # type: ignore[return-value]


def _venue_error(exc: Exception) -> VenueError:
    if isinstance(exc, VenueError):
        return exc
    permanent = isinstance(exc, _PERMANENT)
    return VenueError(f"binance {type(exc).__name__}: {_clean(exc)}", transient=not permanent)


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


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def _s(value: Decimal) -> str:
    return format(value.normalize(), "f")
