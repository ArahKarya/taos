"""B50: validasi profil IDR untuk Indodax/Tokocrypto (paper/shadow, tanpa order live)."""

from typing import Any

import pytest

from taos.config.schema import TaosConfig
from taos.config.validate import validate_combinations

# Profil contoh runbook `indodax-idr`: override yang wajib untuk IDR dan cache CDN Indodax.
GOOD_RISK: dict[str, Any] = {
    "allowlist": {"indodax": ["BTC/IDR"]},
    "max_price_age_s": 35,
    "stop_attach_timeout_s": 35,
}


def _config(exchange: str = "indodax", **overrides: Any) -> TaosConfig:
    venue: dict[str, Any] = {"type": "paper", "exchange": exchange}
    venue.update(overrides.pop("venue", {}))
    risk = dict(GOOD_RISK)
    risk["allowlist"] = {"indodax": risk["allowlist"]["indodax"]}
    risk.update(overrides.pop("risk", {}))
    values: dict[str, Any] = {"base_currency": "IDR", "equity_allocation": 10_000_000,
                              "venues": {"indodax": venue}, "risk": risk}  # fmt: skip
    values.update(overrides)
    return TaosConfig.model_validate(values)


def _issues(config: TaosConfig) -> dict[str, str]:
    return {issue.field: issue.reason for issue in validate_combinations(config)}


@pytest.mark.parametrize("exchange", ["indodax", "tokocrypto"])
def test_runbook_idr_profile_is_valid(exchange: str) -> None:
    assert _issues(_config(exchange)) == {}


def test_usd_defaults_make_no_sense_in_idr() -> None:
    # equity_allocation default 300 IDR: order terbesar 6 IDR < minimum Indodax 10.000 IDR.
    issues = _issues(_config(equity_allocation=300))

    assert "minimum equity_allocation needed: 500,000" in issues["equity_allocation"]


def test_idr_venue_needs_an_idr_profile() -> None:
    issues = _issues(_config(base_currency="USDT"))

    assert "set base_currency: IDR" in issues["base_currency"]


def test_symbols_must_be_quoted_in_idr() -> None:
    issues = _issues(_config(risk={"allowlist": {"indodax": ["BTC/USDT"]}}))

    assert "BTC/USDT" in issues["risk.allowlist.indodax"]


def test_live_modes_are_left_to_runtime_and_doctor() -> None:
    # Penolakan live_micro sama untuk semua bursa data-publik (Bybit/OKX/Indodax/Tokocrypto):
    # RuntimeConfigError saat start dan baris gagal `taos doctor`, bukan error config.
    # Plafon rupiah diisi: yang diuji hanya aturan bursa (batas risiko IDR diuji di risk/).
    config = _config(mode="live_micro", venue={"type": "ccxt"},
                     risk={"max_micro_order_quote": "250000"})  # fmt: skip
    assert _issues(config) == {}


def test_shadow_with_a_ccxt_venue_is_allowed() -> None:
    assert _issues(_config(mode="shadow", venue={"type": "ccxt"})) == {}


def test_usdt_exchanges_are_not_held_to_idr_rules() -> None:
    config = TaosConfig.model_validate(
        {
            "venues": {"okx": {"type": "paper", "exchange": "okx"}},
            "risk": {"allowlist": {"okx": ["BTC/USDT", "ETH/USDT"]}},
        }
    )
    binance_testnet = TaosConfig.model_validate(
        {"venues": {"b": {"type": "ccxt", "exchange": "binance", "testnet": True}}}
    )

    assert _issues(config) == {}
    assert _issues(binance_testnet) == {}


def test_spot_only_and_no_testnet() -> None:
    issues = _issues(_config(venue={"market": "perp", "testnet": True}))

    assert "spot venue" in issues["venues.indodax.market"]
    assert "no testnet" in issues["venues.indodax.testnet"]


def test_indodax_cdn_cache_needs_looser_staleness_limits() -> None:
    issues = _issues(_config(risk={"max_price_age_s": 10, "stop_attach_timeout_s": 10}))

    assert ">= 34" in issues["risk.max_price_age_s"]  # 30 s CDN + poll 2 s + margin 2 s
    assert ">= 33" in issues["risk.stop_attach_timeout_s"]  # 30 s + guardian 1 s + 2 s


def test_tokocrypto_is_not_cdn_cached() -> None:
    config = _config("tokocrypto", risk={"max_price_age_s": 10, "stop_attach_timeout_s": 10})

    assert _issues(config) == {}


def test_indodax_rate_limit_fits_one_symbol_at_default_poll() -> None:
    # 1 simbol: 30 (feed tiap 2 s) + 60 (guardian tiap 1 s) = 90 <= 120 (2/3 dari 180/menit).
    assert _issues(_config()) == {}


def test_two_indodax_symbols_never_fit_because_of_the_guardian_feed() -> None:
    two = {"allowlist": {"indodax": ["BTC/IDR", "ETH/IDR"]}}
    # Bahkan dengan poll 60 s: 2 x (1 + 60) = 122 > 120.
    issues = _issues(_config(risk=two, marketdata={"poll_interval_s": 60}))

    assert "122 requests/min" in issues["risk.allowlist.indodax"]
    assert "180/min" in issues["risk.allowlist.indodax"]


def test_tokocrypto_has_no_request_budget_check() -> None:
    config = _config("tokocrypto", risk={"allowlist": {"indodax": ["BTC/IDR", "ETH/IDR"]}})

    assert _issues(config) == {}
