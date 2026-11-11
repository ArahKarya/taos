"""Dekoder penuh data instruksi route Jupiter v6 (IDL jup-ag/jupiter-cpi).

Program Anchor tidak menolak byte berlebih di belakang argumen, jadi membaca "ekor tetap" saja
bisa ditipu (review #133 C1). Di sini setiap byte dibaca berurutan sesuai IDL dan sisa byte
berarti tolak. Varian `Swap` dipin: hanya AMM yang tata letaknya terverifikasi dari transaksi
Jupiter nyata (`tests/fixtures/jupiter_swaps.json`); varian lain = tolak.
"""

import struct
from collections import defaultdict
from dataclasses import dataclass
from typing import Final

from solders.pubkey import Pubkey

from taos.signer import programs as p
from taos.signer.txview import PolicyViolation

_BPS: Final = 10_000
_MAX_STEPS: Final = 16
_FLAG: Final = frozenset({0, 1})  # bool (a_to_b) atau enum Side tanpa data (Bid/Ask)


@dataclass(frozen=True)
class SwapVariant:
    """Varian `Swap` yang dipin beserta tata letak akun leg-nya di remaining accounts route.

    Tata letak dari instruksi AMM di IDL jupiter-cpi (`whirlpoolSwap`, `raydiumClmmSwap`,
    `meteoraDlmmSwap`) dan dicocokkan dengan transaksi Jupiter nyata (`tests/fixtures`): leg
    dimulai dengan akun program AMM; leg `variable` diikuti tick/bin array tambahan dan diakhiri
    alamat program Jupiter. Semua offset dihitung di dalam leg (program AMM = 0):
    `authority`; `user_accounts` = (sumber, tujuan) leg; `token_programs` = posisi program token;
    `mints` = posisi mint pool (hanya DLMM menaruh mint di leg-nya). Whirlpool: `a_to_b` = 0
    membalik sumber/tujuan (A->B memakai tokenOwnerAccountA sebagai sumber).
    """

    name: str
    payload: int  # byte payload setelah tag; semua payload dipin berupa flag 0/1
    program: Pubkey
    accounts: int
    variable: bool
    authority: int
    user_accounts: tuple[int, int]
    token_programs: tuple[int, ...]
    mints: tuple[int, ...] = ()
    flips_on_payload: bool = False

    def user_direction(self, payload: bytes) -> tuple[int, int]:
        """(offset sumber, offset tujuan) leg untuk payload langkah ini."""
        source, destination = self.user_accounts
        if self.flips_on_payload and payload == b"\x00":
            return destination, source
        return source, destination


# Tag = indeks varian `Swap` di IDL; dicocokkan dengan transaksi nyata (fixture).
SWAP_VARIANTS: Final[dict[int, SwapVariant]] = {
    17: SwapVariant("Whirlpool", 1, p.WHIRLPOOL, 12, False, 2, (4, 6), (1,), (), True),
    26: SwapVariant("RaydiumClmm", 0, p.RAYDIUM_CLMM, 11, True, 1, (4, 5), (9,)),
    38: SwapVariant("MeteoraDlmm", 0, p.METEORA_DLMM, 16, True, 11, (5, 6), (12, 13), (7, 8)),
}


@dataclass(frozen=True)
class RouteStep:
    variant: int
    percent: int
    input_index: int
    output_index: int
    payload: bytes = b""


@dataclass(frozen=True)
class JupiterRoute:
    shared: bool
    authority_id: int  # `id` shared_accounts_route (PDA ["authority", [id]]); 0 untuk route
    steps: tuple[RouteStep, ...]
    in_amount: int
    quoted_out: int
    slippage_bps: int
    platform_fee_bps: int

    @property
    def min_out(self) -> int:
        # Dibulatkan ke atas seperti `otherAmountThreshold` quote Jupiter (selisih <= 1 unit
        # terkecil dari pembulatan ke bawah).
        return -(-self.quoted_out * (_BPS - self.slippage_bps) // _BPS)


class _Reader:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    def take(self, size: int) -> bytes:
        end = self._pos + size
        if end > len(self._data):
            raise PolicyViolation("Jupiter instruction data too short")
        chunk = self._data[self._pos : end]
        self._pos = end
        return chunk

    def u8(self) -> int:
        return self.take(1)[0]

    def unpack(self, fmt: str) -> tuple[int, ...]:
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))

    def finish(self) -> None:
        if self._pos != len(self._data):
            raise PolicyViolation("Jupiter instruction has trailing bytes")


def decode_route(data: bytes) -> JupiterRoute:
    reader = _Reader(data)
    head = reader.take(8)
    authority_id = 0
    if head == p.JUPITER_SHARED_ROUTE:
        shared = True
        authority_id = reader.u8()
    elif head == p.JUPITER_ROUTE:
        shared = False
    else:
        raise PolicyViolation("Jupiter instruction variant not allowed (exact-in route only)")
    steps = _route_plan(reader)
    in_amount, quoted_out, slippage_bps, fee_bps = reader.unpack("<QQHB")
    reader.finish()
    if fee_bps != 0:
        raise PolicyViolation("Jupiter platform fee is not allowed")
    if slippage_bps > _BPS:
        raise PolicyViolation("Jupiter slippage is out of range")
    return JupiterRoute(shared, authority_id, steps, in_amount, quoted_out, slippage_bps, fee_bps)


def _route_plan(reader: _Reader) -> tuple[RouteStep, ...]:
    (count,) = reader.unpack("<I")
    if count == 0:
        raise PolicyViolation("Jupiter route plan is empty")
    if count > _MAX_STEPS:
        raise PolicyViolation(f"Jupiter route plan has more than {_MAX_STEPS} steps")
    steps = tuple(_step(reader) for _ in range(count))
    _check_plan(steps)
    return steps


def _step(reader: _Reader) -> RouteStep:
    tag = reader.u8()
    variant = SWAP_VARIANTS.get(tag)
    if variant is None:
        raise PolicyViolation(f"Jupiter swap variant {tag} is not allowed")
    payload = reader.take(variant.payload)
    if any(byte not in _FLAG for byte in payload):
        raise PolicyViolation(f"Jupiter {variant.name} payload is invalid")
    percent, input_index, output_index = reader.take(3)
    return RouteStep(tag, percent, input_index, output_index, payload)


def _check_plan(steps: tuple[RouteStep, ...]) -> None:
    """Indeks token di rentang [0, n], maju (input < output), dan persen per input = 100."""
    shares: defaultdict[int, int] = defaultdict(int)
    for step in steps:
        if not 1 <= step.percent <= 100:
            raise PolicyViolation("Jupiter route step percent is out of range")
        if not step.input_index < step.output_index <= len(steps):
            raise PolicyViolation("Jupiter route step index is out of range")
        shares[step.input_index] += step.percent
    if any(total != 100 for total in shares.values()):
        raise PolicyViolation("Jupiter route step percents must sum to 100 per input")
    if 0 not in shares:
        raise PolicyViolation("Jupiter route step index must start at the input token")
