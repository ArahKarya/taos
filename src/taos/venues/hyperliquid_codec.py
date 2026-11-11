"""Aturan kawat Hyperliquid perps (F6L-1): pembulatan, cloid, status, parsing, error bersih.

Fungsi murni tanpa I/O agar bisa diuji langsung; `venues/hyperliquid.py` memakainya.

- Harga: maks 5 angka penting DAN maks `6 - szDecimals` desimal; bilangan bulat selalu boleh.
  Dibulatkan ke arah aman (`domain/rounding.py`): jual naik, beli turun.
- Qty: floor ke `10^-szDecimals`.
- cloid (16 byte): `client_order_id` TAOS (`taos-<6 hex>-<12 hex>-<peran><n>`) dikodekan BALIK
  ke cloid, ditambah checksum sha256, sehingga fill dan order terbuka tetap bisa dikaitkan ke
  order journal setelah restart tanpa state lokal. id lain: sha256[:16] (deterministik, tak
  bisa dibalik; hanya dikenali lewat peta di memori).
- Nilai float dalam payload ditolak (aturan #3): angka finansial Hyperliquid selalu string.
"""

import hashlib
import re
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, InvalidOperation
from typing import cast

from taos.domain.rounding import floor_to_step
from taos.domain.types import OrderStatus, OrderType, Side, VenueOrder
from taos.venues.base import VenueError

Json = dict[str, object]
QUOTE = "USDC"
SIG_FIGS = 5
PERP_PRICE_DECIMALS = 6
_ZERO = Decimal(0)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MS = timedelta(milliseconds=1)

_MAGIC = 0x7A  # penanda cloid TAOS yang bisa dibalik (versi 1)
_ROLES = "estc"  # urutan kode peran di oms/ids.py: entry, stop, take_profit, close
_TAOS_CID = re.compile(r"taos-([0-9a-f]{6})-([0-9a-f]{12})-([estc])([1-9][0-9]?)")
_CLOID = re.compile(r"0x[0-9a-f]{32}")

_ACTIVE: dict[str, OrderStatus] = {"open": "SUBMITTED", "triggered": "SUBMITTED"}
_FINAL: dict[str, OrderStatus] = {"filled": "FILLED", "rejected": "VENUE_REJECTED"}
_TYPES: dict[str, OrderType] = {
    "Limit": "limit",
    "Market": "market",
    "Stop Market": "stop_market",
    "Stop Limit": "stop_limit",
    "Take Profit Market": "take_profit_market",
}
# Penolakan pasti: order tidak pernah masuk buku (huruf kecil, dicocokkan sebagai substring).
_CERTAIN = (
    "insufficient",  # margin / saldo
    "invalid size",
    "zero size",
    "invalid price",
    "divisible by tick",
    "minimum value",
    "reduce only order would",
    "could not immediately match",
    "invalid tp/sl",
    "no liquidity",
    "away from the reference price",
    "open interest",
    "max position",
    "unknown asset",
    "invalid asset",
    "does not exist",
    "invalid leverage",
)
_MESSAGE = re.compile(r'"(?:error|response)"\s*:\s*"([^"]{1,200})"')
_HEX_SECRET = re.compile(r"(?:0x)?[0-9a-fA-F]{64}")


# --- harga, qty, cloid -------------------------------------------------------------------


def round_price(price: Decimal, sz_decimals: int, *, side: Side) -> Decimal:
    if not is_decimal(price) or price <= 0:
        raise ValueError(f"price must be a positive Decimal, got {price!r}")
    max_decimals = max(PERP_PRICE_DECIMALS - sz_decimals, 0)
    sig_decimals = max(SIG_FIGS - 1 - price.adjusted(), 0)
    quantum = Decimal(1).scaleb(-min(max_decimals, sig_decimals))
    rounding = ROUND_CEILING if side == "sell" else ROUND_FLOOR
    rounded = price.quantize(quantum, rounding=rounding)
    if rounded <= 0:
        raise ValueError(f"price {price} is below the smallest Hyperliquid price step")
    return rounded.normalize()


def is_decimal(value: object) -> bool:
    # Pemeriksaan runtime: anotasi tidak mencegah pemanggil mengirim float.
    return isinstance(value, Decimal)


def floor_qty(qty: Decimal, sz_decimals: int) -> Decimal:
    return floor_to_step(qty, Decimal(1).scaleb(-sz_decimals)).normalize()


def cloid_of(client_order_id: str) -> str:
    match = _TAOS_CID.fullmatch(client_order_id)
    if match is None:
        return "0x" + hashlib.sha256(client_order_id.encode("utf-8")).hexdigest()[:32]
    profile, intent, role, attempt = match.groups()
    body = bytes([_MAGIC]) + bytes.fromhex(profile) + bytes.fromhex(intent)
    body += bytes([_ROLES.index(role), int(attempt)])
    return "0x" + (body + _checksum(client_order_id)).hex()


def client_id_of(cloid: object) -> str | None:
    """`client_order_id` TAOS dari cloid yang dibuat `cloid_of`; None untuk cloid lain."""
    if not isinstance(cloid, str) or not _CLOID.fullmatch(cloid):
        return None
    raw = bytes.fromhex(cloid[2:])
    if raw[0] != _MAGIC or raw[10] >= len(_ROLES) or not 1 <= raw[11] <= 99:
        return None
    cid = f"taos-{raw[1:4].hex()}-{raw[4:10].hex()}-{_ROLES[raw[10]]}{raw[11]}"
    return cid if _checksum(cid) == raw[12:] else None


def _checksum(client_order_id: str) -> bytes:
    return hashlib.sha256(client_order_id.encode("utf-8")).digest()[:4]


def symbol_of(coin: str) -> str:
    return f"{coin}/{QUOTE}:{QUOTE}"


def wire_decimal(value: Decimal) -> str:
    """String kawat Hyperliquid: tanpa nol di belakang dan tanpa notasi eksponen."""
    return format(value.normalize(), "f")


# --- status dan order --------------------------------------------------------------------


def order_status(raw: str, *, ioc: bool) -> OrderStatus:
    if raw in _ACTIVE:
        return _ACTIVE[raw]
    if raw in _FINAL:
        return _FINAL[raw]
    if raw.endswith("Rejected"):
        return "VENUE_REJECTED"
    if raw == "canceled":
        return "EXPIRED" if ioc else "CANCELLED"  # IOC: sisa yang tak terisi kedaluwarsa
    if raw.endswith(("Canceled", "Cancel")):
        return "CANCELLED"  # marginCanceled, scheduledCancel, reduceOnlyCanceled, ...
    # Status tak dikenal tidak boleh tampak "hidup dan sehat" (review #60): tidak pasti.
    raise VenueError(f"hyperliquid returned unknown order status {raw!r}", transient=True)


def venue_order(row: Json, status: str, client_order_id: str) -> VenueOrder:
    ioc = row.get("tif") == "Ioc"
    total = dec(row.get("origSz"))
    left = dec(row.get("sz"))
    mapped = order_status(status, ioc=ioc)
    filled = total - left if mapped != "FILLED" else total
    if mapped == "SUBMITTED" and filled > 0:
        mapped = "PARTIALLY_FILLED"
    kind = _TYPES.get(str(row.get("orderType")), "limit")
    trigger = dec(row.get("triggerPx")) if row.get("isTrigger") else _ZERO
    return VenueOrder(
        client_order_id=client_order_id,
        venue_order_id=str(row.get("oid", "")),
        symbol=symbol_of(str(row.get("coin"))),
        side="buy" if row.get("side") == "B" else "sell",
        type="market" if kind == "limit" and ioc else kind,  # TAOS mengirim market sebagai IOC
        qty=total,
        filled_qty=filled,
        status=mapped,
        limit_price=dec(row.get("limitPx")) or None,
        trigger_price=trigger or None,
        reduce_only=bool(row.get("reduceOnly")),
    )


# --- likuidasi ---------------------------------------------------------------------------


def liquidation_runs(rows: list[Json]) -> tuple[list[list[Json]], list[list[Json]]]:
    """Kelompokkan fill likuidasi satu coin menjadi rangkaian berurutan yang dimulai dari satu
    posisi. Rangkaian yang membuat posisi = 0 lengkap; sisanya (posisi belum rata, atau rangkaian
    terputus karena startPosition tidak menyambung) parsial."""
    ordered = sorted(rows, key=lambda r: (dec(r.get("time")), dec(r.get("tid"))))
    complete: list[list[Json]] = []
    partial: list[list[Json]] = []
    run: list[Json] = []
    position = _ZERO
    for row in ordered:
        start = dec(row.get("startPosition"))
        if run and start != position:
            partial.append(run)
            run = []
        run.append(row)
        size = dec(row.get("sz"))
        position = start + (size if row.get("side") == "B" else -size)
        if position == 0:
            complete.append(run)
            run = []
    if run:
        partial.append(run)
    return complete, partial


# --- error -------------------------------------------------------------------------------


def clean_error(exc: Exception, *, secrets: Iterable[str]) -> str:
    """Pesan Hyperliquid saja; teks lain (URL, header, kunci) tidak pernah ikut."""
    match = _MESSAGE.search(str(exc))
    text = match.group(1) if match else type(exc).__name__
    return redact(text, secrets)


def redact(text: str, secrets: Iterable[str]) -> str:
    for secret in secrets:
        if len(secret) >= 8:
            text = text.replace(secret, "<redacted>").replace(
                secret.removeprefix("0x"), "<redacted>"
            )
    # Bentuk private key (64 hex) disensor juga bila datang dari sumber yang tak dikenal.
    return _HEX_SECRET.sub("<redacted>", text)


def is_certain_rejection(message: str) -> bool:
    lowered = message.lower()
    return any(pattern in lowered for pattern in _CERTAIN)


# --- parsing nilai -----------------------------------------------------------------------


def dec(value: object) -> Decimal:
    """String/int Hyperliquid -> Decimal. Float = payload sudah rusak presisinya: ditolak."""
    if value is None or value == "":
        return _ZERO
    if isinstance(value, (float, bool)):
        raise VenueError("hyperliquid payload contains a float; refusing to parse", transient=False)
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        raise VenueError(f"hyperliquid returned a non-decimal value {value!r}"[:200],
                         transient=False) from None  # fmt: skip
    if not parsed.is_finite():
        raise VenueError("hyperliquid returned a non-finite value", transient=False)
    return parsed


def ms_to_dt(value: object) -> datetime:
    return _EPOCH + timedelta(milliseconds=int(dec(value)))


def dt_to_ms(moment: datetime) -> int:
    return (moment - _EPOCH) // _MS


def obj(value: object) -> Json:
    return cast("Json", value) if isinstance(value, dict) else {}


def items(value: object) -> list[object]:
    return cast("list[object]", value) if isinstance(value, list) else []
