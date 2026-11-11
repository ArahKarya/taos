"""Token on-chain (F7): registry token, mint Solana / kontrak ERC-20, konversi jumlah <-> unit.

Jumlah on-chain adalah bilangan bulat unit terkecil (lamport, wei / 10^decimals). Konversi selalu
eksak: `Decimal` -> unit dibulatkan ke BAWAH (qty tidak pernah naik diam-diam), unit -> `Decimal`
tanpa pembulatan.
"""

from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal, localcontext

from taos.domain.evm import DEPLOYMENTS, is_checksum_address

BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_INDEX = {char: index for index, char in enumerate(BASE58_ALPHABET)}
MINT_BYTES = 32
MAX_DECIMALS = 18
NATIVE_SOL_MINT = "So11111111111111111111111111111111111111112"
LAMPORTS_PER_SOL = 10**9
# Fee dasar Solana per tanda tangan; swap Jupiter paper = satu tanda tangan (fee payer).
BASE_FEE_LAMPORTS = 5000
SOLANA = "solana"


def native_token_id(chain: str) -> str:
    """Id token pembayar fee jaringan: SOL native (Solana) atau WETH (EVM: ETH native = WETH)."""
    if chain == SOLANA:
        return NATIVE_SOL_MINT
    return DEPLOYMENTS[chain].weth


def base58_decode(text: str) -> bytes:
    if not text:
        raise ValueError("empty base58 string")
    value = 0
    for char in text:
        try:
            value = value * 58 + _INDEX[char]
        except KeyError:
            raise ValueError(f"invalid base58 character {char!r}") from None
    body = value.to_bytes((value.bit_length() + 7) // 8, "big") if value else b""
    leading = len(text) - len(text.lstrip("1"))
    return b"\x00" * leading + body


def is_mint(text: str) -> bool:
    """Alamat mint Solana: base58 yang terdekode tepat 32 byte."""
    try:
        return len(base58_decode(text)) == MINT_BYTES
    except ValueError:
        return False


def _check_decimals(decimals: int) -> None:
    if isinstance(decimals, bool) or not 0 <= decimals <= MAX_DECIMALS:
        raise ValueError(f"decimals must be an integer 0..{MAX_DECIMALS}")


def to_units(amount: Decimal, decimals: int) -> int:
    """Jumlah token -> unit terkecil, dibulatkan ke bawah. Negatif ditolak."""
    _check_decimals(decimals)
    if not isinstance(amount, Decimal) or not amount.is_finite():  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError("amount must be a finite Decimal")
    if amount < 0:
        raise ValueError("amount cannot be negative")
    sign, digits, exponent = amount.as_tuple()
    shifted = Decimal((sign, digits, int(exponent) + decimals))  # geser eksak, tanpa konteks
    with localcontext() as ctx:
        ctx.prec = max(len(digits) + decimals + 2, 28)  # cukup lebar: tidak ada pembulatan diam
        return int(shifted.to_integral_value(rounding=ROUND_FLOOR))


def from_units(units: int, decimals: int) -> Decimal:
    """Unit terkecil -> jumlah token, eksak."""
    _check_decimals(decimals)
    if isinstance(units, bool) or units < 0:
        raise ValueError("units must be a non-negative integer")
    sign, digits, exponent = Decimal(units).as_tuple()
    return Decimal((sign, digits, int(exponent) - decimals))  # eksak, tanpa konteks pembulatan


def unit_step(decimals: int) -> Decimal:
    _check_decimals(decimals)
    return Decimal(1).scaleb(-decimals)


@dataclass(frozen=True)
class Token:
    """Satu token di registry venue DEX. `reference`: simbol Binance untuk candle (token base).

    `mint` = id token on-chain: mint base58 di Solana, alamat kontrak ERC-20 (EIP-55) di EVM.
    """

    symbol: str
    mint: str
    decimals: int
    reference: str | None = None
    chain: str = SOLANA

    def __post_init__(self) -> None:
        if self.chain == SOLANA:
            if not is_mint(self.mint):
                raise ValueError(f"{self.symbol}: mint is not a base58 32-byte address")
        elif self.chain not in DEPLOYMENTS:
            raise ValueError(f"{self.symbol}: unsupported chain {self.chain!r}")
        elif not is_checksum_address(self.mint):
            raise ValueError(f"{self.symbol}: address is not an EIP-55 checksummed address")
        _check_decimals(self.decimals)

    @property
    def address(self) -> str:
        """Nama EVM untuk `mint`: alamat kontrak ERC-20."""
        return self.mint

    def to_units(self, amount: Decimal) -> int:
        return to_units(amount, self.decimals)

    def from_units(self, units: int) -> Decimal:
        return from_units(units, self.decimals)

    @property
    def step(self) -> Decimal:
        return unit_step(self.decimals)
