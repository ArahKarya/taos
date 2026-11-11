"""EVM (F7-4, B47): alamat EIP-55, deployment Uniswap v3 per chain, dan ABI statis minimal.

Alamat kontrak di config wajib ber-checksum EIP-55 (huruf besar/kecil = bit keccak alamat):
salah ketik satu karakter hampir pasti tertangkap, dan alamat huruf kecil semua (tanpa checksum)
ditolak supaya operator menyalin alamat dari sumber resmi apa adanya.

ABI hanya untuk tipe statis (address, uint<N>): setiap nilai satu word 32 byte big-endian. Tidak
ada tipe dinamis, jadi encoder/decoder tangan cukup dan eksak (bilangan bulat Python).
"""

import re
from dataclasses import dataclass

from taos.domain.keccak import keccak256

ADDRESS_HEX = 40
WORD_BYTES = 32
ETH_DECIMALS = 18
# Gas dasar setiap transaksi EVM; `gasEstimate` QuoterV2 hanya menghitung eksekusi swap.
TX_BASE_GAS = 21_000
# Tier fee pool Uniswap v3 (hundredths of a bip): 0.01%, 0.05%, 0.3%, 1%.
UNISWAP_V3_FEE_TIERS = (100, 500, 3000, 10000)
# Default: tier likuid utama (0.05% dan 0.3%) -> batch quote 5 item (budget item RPC publik Base).
DEFAULT_FEE_TIERS = (500, 3000)
_ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")


@dataclass(frozen=True)
class EvmDeployment:
    """Konstanta satu chain EVM. `weth` = token pembayar gas (ETH native dihargai sebagai WETH)."""

    chain_id: int
    rpc_url: str
    quoter_v2: str
    weth: str


# Base mainnet. QuoterV2 dari dokumentasi deployment resmi Uniswap
# (developers.uniswap.org/docs/protocols/v3/deployments/v3-base-deployments, dibaca 2026-11-11)
# dan dikonfirmasi read-only: eth_getCode berisi selector c6a5026a/bd21704a, eth_call 1 WETH ->
# USDC fee 500 mengembalikan 4 word (amountOut, sqrtPriceX96After, ticks, gasEstimate).
# WETH Base = predeploy OP Stack 0x4200...0006. RPC publik gratis dari Base (dibatasi laju).
BASE = EvmDeployment(
    chain_id=8453,
    rpc_url="https://mainnet.base.org",
    quoter_v2="0x3d4e44Eb1374240CE5F1B871ab261CD16335B76a",
    weth="0x4200000000000000000000000000000000000006",
)
DEPLOYMENTS: dict[str, EvmDeployment] = {"base": BASE}


def to_checksum_address(address: str) -> str:
    """Alamat 0x + 40 hex (huruf apa pun) -> bentuk EIP-55."""
    if not _ADDRESS.match(address):
        raise ValueError("address must be 0x followed by 40 hex characters")
    lower = address[2:].lower()
    digest = keccak256(lower.encode("ascii")).hex()
    # Nibble hash >= 8 -> huruf hex di posisi itu ditulis kapital (EIP-55).
    pairs = zip(lower, digest[:ADDRESS_HEX], strict=True)
    return "0x" + "".join(c.upper() if c.isalpha() and int(h, 16) >= 8 else c for c, h in pairs)


def is_checksum_address(address: str) -> bool:
    try:
        return to_checksum_address(address) == address
    except ValueError:
        return False


# --- ABI statis --------------------------------------------------------------------------------


def selector(signature: str) -> bytes:
    """4 byte pertama keccak tanda tangan kanonis, mis. `transfer(address,uint256)`."""
    return keccak256(signature.encode("ascii"))[:4]


def encode_uint(value: int, bits: int = 256) -> bytes:
    if isinstance(value, bool) or not 0 <= value < 1 << bits:
        raise ValueError(f"value does not fit uint{bits}")
    return value.to_bytes(WORD_BYTES, "big")


def encode_address(address: str) -> bytes:
    if not _ADDRESS.match(address):
        raise ValueError("address must be 0x followed by 40 hex characters")
    return bytes.fromhex(address[2:]).rjust(WORD_BYTES, b"\x00")


def decode_words(data: str, count: int) -> tuple[int, ...]:
    """Hasil `eth_call` (hex 0x...) -> tepat `count` word uint256. Panjang lain = error."""
    if not data.startswith("0x") or len(data) != 2 + count * WORD_BYTES * 2:
        raise ValueError(f"expected {count} ABI words, got {max(len(data) - 2, 0) // 2} bytes")
    raw = bytes.fromhex(data[2:])
    return tuple(
        int.from_bytes(raw[i : i + WORD_BYTES], "big") for i in range(0, len(raw), WORD_BYTES)
    )


def check_uint(value: int, bits: int, what: str) -> int:
    """Word yang dideklarasikan uint<bits> tidak boleh punya bit di atasnya (respons rusak)."""
    if value >> bits:
        raise ValueError(f"{what} does not fit uint{bits}")
    return value
