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
    assert venue.fee_tiers == (500, 3000)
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


# --- budget laju RPC publik Base (review #132 H1 untuk EVM) ----------------------------------


def test_evm_defaults_fit_the_base_rpc_budget_and_default_staleness() -> None:
    venue = _config().venues["uni"]

    assert (venue.quote_ttl_s, venue.book_multiples) == (5, (1,))
    assert venue.fee_tiers == (500, 3000)  # 5 item per quote
    assert venue.quote_notional == 500
    explicit = _config({"quote_ttl_s": 10},
                       risk={"allowlist": {"uni": ["WETH/USDC"]}, "max_price_age_s": 15,
                             "stop_attach_timeout_s": 15})  # fmt: skip
    assert explicit.venues["uni"].quote_ttl_s == 10
    assert _issues(explicit) == {}


ALL_TIERS = [100, 500, 3000, 10000]  # 9 item per quote


def test_feed_budget_counts_batch_items() -> None:
    reason = _issues(_config({"quote_ttl_s": 1, "fee_tiers": ALL_TIERS}))["venues.uni.quote_ttl_s"]

    assert "Base public RPC" in reason
    assert "18 Base public RPC JSON-RPC items" in reason  # beli + jual x 9 item
    assert "rate budget" in reason
    assert ">= 2" in reason
    assert "venues.uni.quote_ttl_s" not in _issues(_config({"quote_ttl_s": 1}))  # 10 item muat


def test_book_levels_must_fit_the_order_lane() -> None:
    reason = _issues(_config({"book_multiples": [1, 2]}))["venues.uni.book_multiples"]

    assert "15 Base public RPC JSON-RPC items" in reason  # (2 + 1) quote x 5 item
    assert "at most 1 level" in reason
    assert _issues(_config({"book_multiples": [1, 2], "fee_tiers": [500]})) == {}  # 3 x 3 item


def test_symbols_per_venue_follow_the_feed_budget() -> None:
    tokens = {"WETH": WETH, "USDC": USDC, "CBBTC": CBBTC}
    two = {"allowlist": {"uni": ["WETH/USDC", "CBBTC/USDC"]}}
    busy = {"tokens": tokens, "fee_tiers": ALL_TIERS, "quote_ttl_s": 2}

    assert "one symbol" in _issues(_config(busy, risk=two))["risk.allowlist.uni"]
    assert _issues(_config({**busy, "quote_ttl_s": 4}, risk=two)) == {}  # 2 x 18 <= 4 x 10


def test_cached_quote_must_stay_fresh_for_risk_and_guardian() -> None:
    issues = _issues(_config({"quote_ttl_s": 10}))

    assert "max_price_age_s" in issues["risk.max_price_age_s"]
    assert "stop_attach_timeout_s" in issues["risk.stop_attach_timeout_s"]


def test_freshness_counts_the_wait_between_legs() -> None:
    # 9 item per quote: beli + jual (18) tidak muat jalur feed 10 sekaligus -> leg jual menunggu
    # 1 s, dan umur quote (leg tertua) bertambah 1 s (review #136 M1e).
    assert _issues(_config({"quote_ttl_s": 6})) == {}
    issues = _issues(_config({"quote_ttl_s": 6, "fee_tiers": ALL_TIERS}))

    assert ">= 11" in issues["risk.max_price_age_s"]


def test_evm_fields_on_non_evm_venues_and_base_url_on_base_are_rejected() -> None:
    cex = TaosConfig.model_validate({"venues": {"paper": {
        "type": "paper", "rpc_url": "https://x.org", "fee_tiers": [500]}}})  # fmt: skip
    issues = _issues(cex)
    assert "EVM DEX" in issues["venues.paper.rpc_url"]
    assert "venues.paper.fee_tiers" in issues
    assert "chain base" in _issues(_config({"base_url": "https://x.org"}))["venues.uni.base_url"]


def test_weth_as_quote_token_is_refused() -> None:
    usdc = {**USDC, "reference": "USDC/USDT"}
    config = _config({"tokens": {"WETH": WETH, "USDC": usdc}}, base_currency="USDC",
                     risk={"allowlist": {"uni": ["USDC/WETH"]}})  # fmt: skip

    assert "WETH as the quote token" in _issues(config)["risk.allowlist.uni"]


def test_non_weth_base_needs_a_weth_reference_for_gas() -> None:
    weth = {k: v for k, v in WETH.items() if k != "reference"}
    config = _config({"tokens": {"WETH": weth, "USDC": USDC, "CBBTC": CBBTC}},
                     risk={"allowlist": {"uni": ["CBBTC/USDC"]}})  # fmt: skip

    assert "reference" in _issues(config)["venues.uni.tokens.WETH"]
