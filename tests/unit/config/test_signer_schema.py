"""Bagian `signer:` config (F7-2): default menolak semua, alamat program terverifikasi."""

from decimal import Decimal

import pytest
from pydantic import ValidationError
from solders import compute_budget, system_program
from solders import token as spl_token

from taos.config.loader import ConfigError, parse_config
from taos.config.signer_schema import (
    ASSOCIATED_TOKEN,
    DEFAULT_PROGRAMS,
    JUPITER_V6,
    TOKEN_2022,
    SignerConfig,
    SignerMintConfig,
)
from taos.signer import programs

USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"


def test_default_program_ids_match_solders_constants() -> None:
    assert str(system_program.ID) in DEFAULT_PROGRAMS
    assert str(compute_budget.ID) in DEFAULT_PROGRAMS
    assert str(spl_token.ID) in DEFAULT_PROGRAMS
    # Tidak ada di solders: alamat publik Jupiter v6, ATA, dan Token-2022.
    assert JUPITER_V6 == "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4"
    assert ASSOCIATED_TOKEN == "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"
    assert TOKEN_2022 == "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
    assert len(DEFAULT_PROGRAMS) == 6


def test_ata_program_id_derives_the_same_address_as_solders() -> None:
    from solders.keypair import Keypair  # noqa: PLC0415
    from solders.pubkey import Pubkey  # noqa: PLC0415
    from solders.token.associated import get_associated_token_address  # noqa: PLC0415

    from taos.signer.rules import wallet_atas  # noqa: PLC0415

    wallet, mint = Keypair().pubkey(), Pubkey.from_string(USDC)

    assert get_associated_token_address(wallet, mint) in wallet_atas(wallet, mint)
    assert Pubkey.from_string(ASSOCIATED_TOKEN) == programs.ASSOCIATED_TOKEN


def test_default_signer_config_allows_no_mint() -> None:
    assert SignerConfig().mints == {}


def _mint(**kw: object) -> SignerMintConfig:
    base: dict[str, object] = {
        "mint": USDC,
        "decimals": 6,
        "max_in_per_tx": Decimal(10),
        "max_in_per_day": Decimal(20),
    }
    return SignerMintConfig.model_validate({**base, **kw})


def test_day_limit_must_cover_one_transaction() -> None:
    with pytest.raises(ValidationError, match="max_in_per_day"):
        _mint(max_in_per_day=Decimal(5))


def test_float_amount_rejected() -> None:
    with pytest.raises(ValidationError, match="float"):
        _mint(max_in_per_tx=0.5)


def test_duplicate_mints_rejected() -> None:
    with pytest.raises(ValidationError, match="same mint twice"):
        SignerConfig(mints={"A": _mint(), "B": _mint()})


@pytest.mark.parametrize("bad", ["0OIl" * 10, "short", ""])
def test_invalid_addresses_rejected(bad: str) -> None:
    with pytest.raises(ValidationError):
        _mint(mint=bad)
    with pytest.raises(ValidationError):
        SignerConfig(allowed_programs=(bad,))


def test_signer_section_parses_from_yaml() -> None:
    config = parse_config(
        f"signer:\n  mints:\n    USDC: {{mint: {USDC}, decimals: 6, "
        "max_in_per_tx: 25.5, max_in_per_day: 100}\n"
    )

    assert config.signer.mints["USDC"].max_in_per_tx == Decimal("25.5")


def test_unknown_signer_field_rejected() -> None:
    with pytest.raises(ConfigError):
        parse_config("signer:\n  key_path: /etc/passwd\n")


def test_hardened_defaults() -> None:
    config = SignerConfig()

    assert config.allow_swap is False
    assert config.allowed_peer_uids == ()
    assert config.allow_unverified_peer is False
    assert config.quote_url.startswith("https://lite-api.jup.ag/")


def test_quote_url_must_be_https() -> None:
    with pytest.raises(ValidationError):
        SignerConfig(quote_url="http://lite-api.jup.ag/swap/v1/quote")


def test_mint_token_2022_flag_defaults_off() -> None:
    assert _mint().token_2022 is False
