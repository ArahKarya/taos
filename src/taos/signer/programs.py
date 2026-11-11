"""Alamat program Solana dan tata letak instruksi yang dipahami kebijakan signer."""

import hashlib
from typing import Final

from solders.pubkey import Pubkey

from taos.config import signer_schema

JUPITER_V6: Final = Pubkey.from_string(signer_schema.JUPITER_V6)
COMPUTE_BUDGET: Final = Pubkey.from_string(signer_schema.COMPUTE_BUDGET)
ASSOCIATED_TOKEN: Final = Pubkey.from_string(signer_schema.ASSOCIATED_TOKEN)
TOKEN: Final = Pubkey.from_string(signer_schema.TOKEN)
TOKEN_2022: Final = Pubkey.from_string(signer_schema.TOKEN_2022)
SYSTEM: Final = Pubkey.from_string(signer_schema.SYSTEM)
TOKEN_PROGRAMS: Final = (TOKEN, TOKEN_2022)
# Mint SOL terbungkus (wSOL); swap dari/ke SOL native memakai ATA wSOL milik wallet.
WRAPPED_SOL_MINT: Final = Pubkey.from_string("So11111111111111111111111111111111111111112")


def anchor_discriminator(name: str) -> bytes:
    """8 byte pertama sha256("global:<nama>"), konvensi instruksi Anchor."""
    return hashlib.sha256(f"global:{name}".encode()).digest()[:8]


# Jupiter v6 (IDL jup-ag/jupiter-cpi). Hanya varian exact-in dengan `in_amount` eksplisit yang
# diterima; varian token-ledger dan exact-out ditolak karena jumlah masuknya tidak tertulis.
JUPITER_ROUTE: Final = anchor_discriminator("route")
JUPITER_SHARED_ROUTE: Final = anchor_discriminator("shared_accounts_route")

# Indeks akun di instruksi Jupiter (urutan dari IDL).
ROUTE_AUTHORITY, ROUTE_SOURCE, ROUTE_USER_DEST, ROUTE_DEST, ROUTE_DEST_MINT = 1, 2, 3, 4, 5
ROUTE_PLATFORM_FEE, ROUTE_FIXED_ACCOUNTS = 6, 9
SHARED_AUTHORITY, SHARED_SOURCE, SHARED_DEST = 2, 3, 6
SHARED_SOURCE_MINT, SHARED_DEST_MINT, SHARED_PLATFORM_FEE, SHARED_FIXED_ACCOUNTS = 7, 8, 9, 13

# Biaya untuk batas fee harian (lamport): fee dasar per tanda tangan dan rent akun token 165 byte.
BASE_FEE_LAMPORTS: Final = 5_000
ATA_RENT_LAMPORTS: Final = 2_039_280
MAX_COMPUTE_UNITS: Final = 1_400_000

# Tag instruksi program bawaan.
CB_SET_LIMIT, CB_SET_PRICE = 2, 3
SYSTEM_TRANSFER = 2
TOKEN_TRANSFER, TOKEN_CLOSE, TOKEN_TRANSFER_CHECKED, TOKEN_SYNC_NATIVE = 3, 9, 12, 17
ATA_CREATE, ATA_CREATE_IDEMPOTENT = 0, 1
