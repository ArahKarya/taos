"""F7-4: venue DEX EVM (`chain: base`, Uniswap v3) di config — alamat EIP-55, WETH, field chain."""

from typing import Any

import pytest
from pydantic import ValidationError

from taos.config.schema import TaosConfig
from taos.config.validate import ConfigIssue, validate_combinations

WETH = {"address": "0x4200000000000000000000000000000000000006", "decimals": 18,
        "reference": "ETH/USDT"}  # fmt: skip
USDC = {"address": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "decimals": 6}
CBBTC = {"address": "0xcbB7C0000aB88B473b1f5aFd9ef808440eed33Bf", "decimals": 8,
         "reference": "BTC/USDT"}  # fmt: skip
SOL_MINT = "So11111111111111111111111111111111111111112"


def _config(venue: dict[str, Any] | None = None, **overrides: Any) -> TaosConfig:
    uni: dict[str, Any] = {"type": "paper", "chain": "base",
                           "tokens": {"WETH": WETH, "USDC": USDC}}  # fmt: skip
    uni.update(venue or {})
    values: dict[str, Any] = {
        "base_currency": "USDC",
        "venues": {"uni": uni},
        "risk": {"allowlist": {"uni": ["WETH/USDC"]}},
    }
    values.update(overrides)
    return TaosConfig.model_validate(values)


def _issues(config: TaosConfig) -> dict[str, str]:
    found: list[ConfigIssue] = validate_combinations(config)
    return {issue.field: issue.reason for issue in found}


def test_valid_evm_profile_with_defaults() -> None:
    config = _config()
    venue = config.venues["uni"]

    assert _issues(config) == {}
    assert venue.chain == "base"
    assert venue.market == "spot"
    assert venue.rpc_url is None  # = RPC publik Base
    assert venue.quoter_address is None  # = QuoterV2 resmi Base
    assert venue.fee_tiers == (100, 500, 3000, 10000)
    assert venue.tokens["USDC"].token_id == USDC["address"]


def test_overrides_are_accepted() -> None:
    config = _config({"rpc_url": "https://base-rpc.example.org", "fee_tiers": [500, 3000],
                      "quoter_address": "0x3d4e44Eb1374240CE5F1B871ab261CD16335B76a"})  # fmt: skip

    assert _issues(config) == {}
    assert config.venues["uni"].fee_tiers == (500, 3000)


@pytest.mark.parametrize(
    ("token", "message"),
    [
        ({**USDC, "address": USDC["address"].lower()}, "EIP-55"),  # tanpa checksum
        ({**USDC, "address": USDC["address"].replace("fCD6", "fcD6")}, "EIP-55"),
        ({**USDC, "address": USDC["address"][:-2]}, "EIP-55"),
        ({**USDC, "mint": SOL_MINT}, "exactly one"),
        ({"decimals": 6}, "exactly one"),
    ],
)
def test_token_addresses_are_validated(token: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        _config({"tokens": {"WETH": WETH, "USDC": token}})


@pytest.mark.parametrize(
    ("venue", "message"),
    [
        ({"rpc_url": "http://mainnet.base.org"}, "pattern"),
        ({"quoter_address": "0x3d4e44eb1374240ce5f1b871ab261cd16335b76a"}, "EIP-55"),
        ({"fee_tiers": [500, 250]}, "fee_tiers"),
        ({"fee_tiers": [3000, 500]}, "fee_tiers"),
        ({"fee_tiers": []}, "at least 1"),
    ],
)
def test_evm_venue_fields_are_validated(venue: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        _config(venue)


def test_base_tokens_need_addresses_not_mints() -> None:
    sol_style = {"mint": SOL_MINT, "decimals": 9}
    issues = _issues(_config({"tokens": {"WETH": WETH, "USDC": USDC, "SOL": sol_style}}))

    assert "address" in issues["venues.uni.tokens.SOL"]


def test_weth_must_be_registered_for_gas() -> None:
    config = _config({"tokens": {"USDC": USDC, "CBBTC": CBBTC}},
                     risk={"allowlist": {"uni": ["CBBTC/USDC"]}})  # fmt: skip

    reason = _issues(config)["venues.uni.tokens"]
    assert "WETH" in reason
    assert "0x4200000000000000000000000000000000000006" in reason


def test_duplicate_addresses_rejected() -> None:
    issues = _issues(_config({"tokens": {"WETH": WETH, "USDC": USDC, "USDC2": USDC}}))

    assert "address" in issues["venues.uni.tokens"]


def test_foreign_chain_fields_are_rejected() -> None:
    assert "venues.uni.priority_fee_lamports" in _issues(_config({"priority_fee_lamports": 1}))
    solana: dict[str, Any] = {"type": "paper", "chain": "solana", "rpc_url": "https://x.org",
                              "tokens": {"SOL": {"mint": SOL_MINT, "decimals": 9}}}  # fmt: skip
    config = TaosConfig.model_validate({"base_currency": "USDC", "venues": {"jup": solana}})
    assert "venues.jup.rpc_url" in _issues(config)


def test_evm_dex_is_paper_only_and_spot() -> None:
    issues = _issues(_config({"type": "ccxt", "exchange": "x", "market": "perp"}, mode="shadow"))

    assert "EVM signer" in issues["venues.uni.type"]
    assert "venues.uni.market" in issues


def test_allowlist_rules_apply_to_evm_too() -> None:
    issues = _issues(_config(risk={"allowlist": {"uni": ["WETH/USDC", "CBBTC/USDC"]}}))

    assert "CBBTC" in issues["risk.allowlist.uni"]
