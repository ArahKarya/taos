"""F7-4: keccak-256, alamat EIP-55, ABI statis, dan token EVM di registry."""

import hashlib
from decimal import Decimal

import pytest

from taos.domain.evm import (
    BASE,
    check_uint,
    decode_words,
    encode_address,
    encode_uint,
    is_checksum_address,
    selector,
    to_checksum_address,
)
from taos.domain.keccak import keccak256
from taos.domain.onchain import Token, native_token_id

USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"


@pytest.mark.parametrize(
    ("data", "digest"),
    [
        (b"", "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"),
        (b"abc", "4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45"),
    ],
)
def test_keccak256_known_vectors(data: bytes, digest: str) -> None:
    assert keccak256(data).hex() == digest


def test_keccak_is_not_fips_sha3() -> None:
    # hashlib.sha3_256 memakai padding 0x06: salah untuk Ethereum.
    assert keccak256(b"") != hashlib.sha3_256(b"").digest()


def test_keccak_multi_block_input() -> None:
    # > 136 byte (rate) melewati beberapa permutasi; nilai dari implementasi referensi Keccak.
    assert keccak256(b"a" * 200).hex() == (
        "96ea54061def936c4be90b518992fdc6f12f535068a256229aca54267b4d084d"
    )


def test_function_selectors() -> None:
    assert selector("transfer(address,uint256)").hex() == "a9059cbb"
    params = "(address,address,uint256,uint24,uint160)"
    assert selector(f"quoteExactInputSingle({params})").hex() == "c6a5026a"
    assert selector(f"quoteExactOutputSingle({params})").hex() == "bd21704a"


@pytest.mark.parametrize(
    "address",
    [
        # Vektor uji dari EIP-55.
        "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed",
        "0xfB6916095ca1df60bB79Ce92cE3Ea74c37c5d359",
        USDC,
        BASE.quoter_v2,
        BASE.weth,
    ],
)
def test_checksum_addresses_round_trip(address: str) -> None:
    assert is_checksum_address(address)
    assert to_checksum_address(address.lower()) == address


@pytest.mark.parametrize(
    "address",
    [
        USDC.lower(),  # tanpa checksum
        USDC.replace("fCD6", "fcD6"),  # satu huruf salah kapital
        USDC[:-1],  # 39 hex
        "833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",  # tanpa 0x
        "0xZZ3589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
    ],
)
def test_bad_addresses_are_rejected(address: str) -> None:
    assert not is_checksum_address(address)


def test_abi_words_are_exact() -> None:
    assert encode_uint(500, 24).hex() == "00" * 29 + "0001f4"
    assert encode_address(USDC).hex() == "00" * 12 + USDC[2:].lower()
    big = 2**256 - 1
    assert decode_words("0x" + encode_uint(big).hex() + encode_uint(7).hex(), 2) == (big, 7)


@pytest.mark.parametrize(("value", "bits"), [(-1, 256), (2**24, 24), (2**256, 256)])
def test_encode_uint_bounds(value: int, bits: int) -> None:
    with pytest.raises(ValueError, match="uint"):
        encode_uint(value, bits)


def test_decode_words_rejects_wrong_length() -> None:
    with pytest.raises(ValueError, match="expected 4 ABI words"):
        decode_words("0x" + "00" * 96, 4)
    with pytest.raises(ValueError, match="uint32"):
        check_uint(2**32, 32, "ticks")


def test_evm_token_needs_checksummed_address() -> None:
    token = Token("USDC", USDC, 6, chain="base")

    assert token.address == USDC
    assert token.to_units(Decimal("1.5")) == 1_500_000
    with pytest.raises(ValueError, match="EIP-55"):
        Token("USDC", USDC.lower(), 6, chain="base")
    with pytest.raises(ValueError, match="unsupported chain"):
        Token("USDC", USDC, 6, chain="ethereum")


def test_native_fee_token_per_chain() -> None:
    assert native_token_id("base") == BASE.weth
    assert native_token_id("solana") == "So11111111111111111111111111111111111111112"
