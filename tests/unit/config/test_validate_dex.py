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
    # Quote ter-cache 10 s (budget laju) butuh batas basi yang lebih longgar dari default 10 s.
    risk: dict[str, Any] = {"allowlist": {"jup": ["SOL/USDC"]}, "max_price_age_s": 15,
                            "stop_attach_timeout_s": 15}  # fmt: skip
    risk.update(overrides.pop("risk", {}))
    values: dict[str, Any] = {"base_currency": "USDC", "venues": {"jup": jup}, "risk": risk}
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


def test_slippage_bound() -> None:
    issues = _issues(_config({"slippage_bps": 400}))

    assert "emergency_slippage_pct" in issues["venues.jup.slippage_bps"]


# --- review #132 H1/L3 -----------------------------------------------------------------------


def test_one_symbol_per_jupiter_venue() -> None:
    usdt = {"mint": "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB", "decimals": 6,
            "reference": "USDC/USDT"}  # fmt: skip
    config = _config({"tokens": {"SOL": SOL, "USDC": USDC, "USDT": usdt}},
                     risk={"allowlist": {"jup": ["SOL/USDC", "USDT/USDC"]}})  # fmt: skip

    assert "one symbol" in _issues(config)["risk.allowlist.jup"]


def test_feed_budget_needs_a_long_enough_quote_ttl() -> None:
    issues = _issues(_config({"quote_ttl_s": 5}))

    assert "rate budget" in issues["venues.jup.quote_ttl_s"]


def test_book_levels_must_fit_the_order_lane() -> None:
    issues = _issues(_config({"book_multiples": [1, 10]}))

    assert "rate budget" in issues["venues.jup.book_multiples"]


def test_cached_quote_must_stay_fresh_for_risk_and_guardian() -> None:
    issues = _issues(_config(risk={"max_price_age_s": 10, "stop_attach_timeout_s": 12}))

    assert "max_price_age_s" in issues["risk.max_price_age_s"]
    assert "stop_attach_timeout_s" in issues["risk.stop_attach_timeout_s"]
    assert _issues(_config(risk={"max_price_age_s": 14, "stop_attach_timeout_s": 13})) == {}


def test_quote_token_sol_is_refused() -> None:
    config = _config({"tokens": {"SOL": SOL, "USDC": {**USDC, "reference": "USDC/USDT"}}},
                     base_currency="USDC", risk={"allowlist": {"jup": ["USDC/SOL"]}})  # fmt: skip

    assert "SOL as the quote token" in _issues(config)["risk.allowlist.jup"]


def test_non_sol_base_needs_a_sol_reference_for_fees() -> None:
    sol = {k: v for k, v in SOL.items() if k != "reference"}
    config = _config({"tokens": {"SOL": sol, "USDC": USDC, "JUP": JUP}},
                     risk={"allowlist": {"jup": ["JUP/USDC"]}})  # fmt: skip

    assert "reference" in _issues(config)["venues.jup.tokens.SOL"]


# --- F7-3 (#130): venue Solana live --------------------------------------------------------


def _live(venue: dict[str, Any] | None = None, **overrides: Any) -> TaosConfig:
    values: dict[str, Any] = {"type": "solana"}
    values.update(venue or {})
    overrides.setdefault("mode", "live_micro")
    return _config(values, **overrides)


def test_live_solana_venue_defaults_to_devnet_with_swaps_off() -> None:
    config = _live()
    venue = config.venues["jup"]

    assert _issues(config) == {}
    assert venue.cluster == "devnet"
    assert venue.solana_rpc_url == "https://api.devnet.solana.com"
    assert venue.live_swaps_acknowledged is False


def test_live_solana_venue_is_live_micro_only() -> None:
    assert "venues.jup.type" in _issues(_live(mode="shadow"))
    assert "venues.jup.type" in _issues(_live(mode="live"))


def test_live_solana_venue_needs_the_solana_chain() -> None:
    assert "venues.jup.chain" in _issues(_live({"chain": None, "tokens": {}}))


def test_mainnet_rpc_needs_the_explicit_cluster() -> None:
    mainnet = _live({"cluster": "mainnet"})

    assert mainnet.venues["jup"].solana_rpc_url == "https://api.mainnet-beta.solana.com"
    assert _issues(mainnet) == {}
    with pytest.raises(ValidationError, match="https"):
        _live({"rpc_url": "http://api.devnet.solana.com"})


def test_live_swaps_on_devnet_are_refused() -> None:
    # Jupiter membangun transaksi mainnet: swap live di devnet tidak masuk akal (review LOW 11).
    issues = _issues(_live({"live_swaps_acknowledged": True}))

    assert "mainnet" in issues["venues.jup.live_swaps_acknowledged"]
    assert _issues(_live({"live_swaps_acknowledged": True, "cluster": "mainnet"})) == {}


def test_rpc_url_with_credentials_must_come_from_the_env_file() -> None:
    # Review M4: kunci penyedia RPC tidak boleh di config.yaml.
    for url in ("https://rpc.example.com/?api-key=abc", "https://user:pw@rpc.example.com/"):
        assert "rpc_url_env" in _issues(_live({"rpc_url": url}))["venues.jup.rpc_url"]
    with pytest.raises(ValidationError):
        _live({"rpc_url": "https://rpc.example.com", "rpc_url_env": "SOLANA_RPC_URL"})
    assert _issues(_live({"rpc_url_env": "SOLANA_RPC_URL"})) == {}


def test_live_swaps_flag_is_only_for_live_solana_venues() -> None:
    assert "venues.jup.live_swaps_acknowledged" in _issues(
        _config({"live_swaps_acknowledged": True})
    )
