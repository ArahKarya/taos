"""F7-1: venue DEX Solana/Jupiter di config (registry token, validasi)."""

from typing import Any

import pytest
from pydantic import ValidationError

from taos.config.schema import TaosConfig
from taos.config.validate import ConfigIssue, validate_combinations

SOL = {"mint": "So11111111111111111111111111111111111111112", "decimals": 9,
       "reference": "SOL/USDT"}  # fmt: skip
USDC = {"mint": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "decimals": 6}
JUP = {"mint": "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN", "decimals": 6,
       "reference": "JUP/USDT"}  # fmt: skip


def _config(venue: dict[str, Any] | None = None, **overrides: Any) -> TaosConfig:
    jup: dict[str, Any] = {"type": "paper", "chain": "solana",
                           "tokens": {"SOL": SOL, "USDC": USDC}}  # fmt: skip
    jup.update(venue or {})
    values: dict[str, Any] = {
        "base_currency": "USDC",
        "venues": {"jup": jup},
        "risk": {"allowlist": {"jup": ["SOL/USDC"]}},
    }
    values.update(overrides)
    return TaosConfig.model_validate(values)


def _issues(config: TaosConfig) -> dict[str, str]:
    found: list[ConfigIssue] = validate_combinations(config)
    return {issue.field: issue.reason for issue in found}


def test_valid_dex_profile() -> None:
    config = _config()
    venue = config.venues["jup"]

    assert _issues(config) == {}
    assert venue.chain == "solana"
    assert venue.market == "spot"  # DEX = spot bagi Risk Engine (B44: long saja)
    assert venue.tokens["SOL"].decimals == 9


@pytest.mark.parametrize(
    ("token", "message"),
    [
        ({**USDC, "mint": "0OIl" * 11}, "base58"),
        ({**USDC, "mint": "So1111"}, "32-byte"),
        ({**USDC, "decimals": 19}, "less than or equal"),
        ({**USDC, "decimals": "6"}, "integer"),
        ({**USDC, "reference": "SOLUSDT"}, "pattern"),
    ],
)
def test_token_fields_are_validated(token: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        _config({"tokens": {"SOL": SOL, "USDC": token}})


def test_allowlisted_symbol_needs_both_tokens() -> None:
    issues = _issues(_config(risk={"allowlist": {"jup": ["SOL/USDC", "JUP/USDC"]}}))

    assert "JUP" in issues["risk.allowlist.jup"]


def test_quote_token_must_be_base_currency() -> None:
    usdt = {"mint": "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB", "decimals": 6}
    config = _config({"tokens": {"SOL": SOL, "USDC": USDC, "USDT": usdt}},
                     risk={"allowlist": {"jup": ["SOL/USDT"]}})  # fmt: skip

    assert "base_currency" in _issues(config)["risk.allowlist.jup"]


def test_base_token_needs_reference_symbol() -> None:
    no_ref = {k: v for k, v in JUP.items() if k != "reference"}
    config = _config({"tokens": {"SOL": SOL, "USDC": USDC, "JUP": no_ref}},
                     risk={"allowlist": {"jup": ["JUP/USDC"]}})  # fmt: skip

    assert "reference" in _issues(config)["venues.jup.tokens.JUP"]


def test_native_sol_must_be_registered_for_network_fees() -> None:
    config = _config({"tokens": {"USDC": USDC, "JUP": JUP}},
                     risk={"allowlist": {"jup": ["JUP/USDC"]}})  # fmt: skip

    assert "SOL" in _issues(config)["venues.jup.tokens"]


def test_duplicate_mints_rejected() -> None:
    config = _config({"tokens": {"SOL": SOL, "USDC": USDC, "USDC2": USDC}})

    assert "mint" in _issues(config)["venues.jup.tokens"]


def test_dex_venue_shape_rules() -> None:
    assert "venues.jup.tokens" in _issues(_config({"tokens": {}}))
    assert "venues.jup.market" in _issues(_config({"market": "perp"}))
    assert "venues.jup.type" in _issues(_config({"type": "ccxt", "exchange": "x"},
                                                mode="shadow"))  # fmt: skip
    tokens_without_chain = _config({"chain": None})
    assert "venues.jup.chain" in _issues(tokens_without_chain)


def test_slippage_and_quote_ttl_bounds() -> None:
    issues = _issues(_config({"slippage_bps": 400, "quote_ttl_s": 10}))

    assert "emergency_slippage_pct" in issues["venues.jup.slippage_bps"]
    assert "max_price_age_s" in issues["venues.jup.quote_ttl_s"]
