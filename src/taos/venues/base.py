"""Kontrak venue (FR-VEN-01). Satu-satunya pemanggil `place`/`cancel` adalah OMS."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal, Protocol, runtime_checkable

from taos.domain.types import (
    Balance,
    Fill,
    MarketRules,
    OrderType,
    Side,
    VenueAck,
    VenueOrder,
)


@dataclass(frozen=True)
class VenueCapabilities:
    native_stop: bool
    attached_stop: bool = False
    oco: bool = False
    reduce_only_native: bool = False
    cancel_on_disconnect: bool = False
    # Perps (F6): posisi bertanda dengan margin; tidak ada saldo base untuk dijual.
    perp: bool = False


@dataclass(frozen=True)
class OrderRequest:
    """Order yang sudah disetujui Risk Engine dan dinormalkan OMS, siap dikirim ke venue."""

    client_order_id: str
    symbol: str
    side: Side
    type: OrderType
    qty: Decimal
    limit_price: Decimal | None = None
    trigger_price: Decimal | None = None
    reduce_only: bool = False
    leverage: Decimal | None = None  # perps (F6); spot mengabaikannya

    def __post_init__(self) -> None:
        for name in ("qty", "limit_price", "trigger_price", "leverage"):
            value: object = getattr(self, name)
            if value is not None and not isinstance(value, Decimal):
                raise TypeError(f"{name} must be Decimal")
        if self.qty <= 0:
            raise ValueError("qty must be > 0")


class VenueError(Exception):
    """Kegagalan berbicara dengan venue (bukan penolakan order). `transient` boleh dicoba ulang."""

    def __init__(self, message: str, *, transient: bool) -> None:
        super().__init__(message)
        self.transient = transient


class VenueBackoffError(VenueError):
    """Request ditahan di sisi TAOS selama jeda batas laju: pasti TIDAK terkirim ke venue."""

    def __init__(self, message: str) -> None:
        super().__init__(message, transient=True)


class PartialFillsError(VenueError):
    """Sebagian fill terbaca, sebagian tidak (mis. satu simbol timeout). `fills` = yang terbaca;
    pemanggil menerapkannya dan mencoba lagi, karena fill lain mungkin tertinggal."""

    def __init__(self, message: str, *, fills: tuple[Fill, ...]) -> None:
        super().__init__(message, transient=True)
        self.fills = fills


class Venue(Protocol):
    name: str

    def capabilities(self) -> VenueCapabilities: ...

    def balances(self) -> Mapping[str, Balance]: ...

    def open_orders(self) -> tuple[VenueOrder, ...]: ...

    def get_order(self, client_order_id: str) -> VenueOrder | None: ...

    def market_rules(self, symbol: str) -> MarketRules: ...

    def place(self, order: OrderRequest) -> VenueAck: ...

    def cancel(self, client_order_id: str) -> VenueAck: ...

    def fetch_fills(self, since: datetime) -> tuple[Fill, ...]: ...

    def is_tradable(self, symbol: str) -> bool:
        """Apakah order untuk simbol ini bisa dieksekusi sekarang (cek ringan, tanpa order)."""
        ...


@dataclass(frozen=True)
class PerpEvent:
    """Event perps dari venue yang tidak berasal dari order TAOS (F6): funding atau likuidasi."""

    id: str
    venue: str
    symbol: str
    kind: Literal["funding", "liquidation"]
    qty: Decimal  # qty posisi bertanda saat event
    price: Decimal  # mark (funding) atau harga likuidasi
    amount: Decimal  # arus kas collateral: funding (+/-) atau sisa margin yang dikembalikan
    period: str
    at: datetime


@dataclass(frozen=True)
class VenuePosition:
    symbol: str
    qty: Decimal  # bertanda
    avg_entry: Decimal
    margin: Decimal
    leverage: Decimal


@runtime_checkable
class PerpVenue(Protocol):
    """Venue perps: posisi bertanda dengan margin, plus event funding/likuidasi (F6)."""

    def perp_positions(self) -> Mapping[str, VenuePosition]: ...

    def fetch_perp_events(self, since: datetime) -> tuple[PerpEvent, ...]: ...


@dataclass(frozen=True)
class TxFeeEvent:
    """Fee jaringan transaksi on-chain yang MENDARAT tetapi GAGAL (B56): terbayar walau order
    tidak terisi. Transaksi yang tidak pernah mendarat tidak pernah dilaporkan.

    `native_units` = fee dari meta transaksi (lamport), None = belum terbaca. `amount` = nilai
    fee dalam token quote `symbol`, None = belum bisa dinilai. OMS mencatat event tanpa nilai
    sebagai TERTUNDA (bukan nol) dan membukukannya sekali begitu venue melaporkannya bernilai."""

    venue: str
    tx_id: str  # signature: kunci idempotensi
    client_order_id: str
    symbol: str
    native_units: int | None
    native_asset: str
    amount: Decimal | None
    at: datetime


@runtime_checkable
class TxFeeVenue(Protocol):
    """Venue on-chain: fee transaksi gagal yang tidak datang lewat fill (B56).

    Wajib melaporkan ulang setiap transaksi gagal yang `at`-nya >= `since` (event yang sama boleh
    dilaporkan berkali-kali; OMS membukukannya sekali)."""

    def fetch_tx_fees(self, since: datetime) -> tuple[TxFeeEvent, ...]: ...


@runtime_checkable
class ServerClock(Protocol):
    """Kemampuan opsional: jam server venue (PRD 8.3 butir 5, pemeriksaan pergeseran jam).

    Hanya venue yang punya endpoint waktu yang andal mengimplementasikannya; venue lain tidak
    diperiksa (dilaporkan "not checked"), bukan ditebak dari timestamp lain.
    """

    def server_time(self) -> datetime:
        """Waktu server (aware, UTC). `VenueError` bila tidak bisa dibaca."""
        ...
