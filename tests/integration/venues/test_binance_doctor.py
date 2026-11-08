"""`taos doctor --live` untuk Binance (F3-1) dengan klien tiruan: tanpa jaringan sungguhan."""

import os

import ccxt

from taos.config.profile import init_profile
from taos.doctor import run_doctor
from tests.integration.venues.fake_binance import FakeBinance

CONFIG = """equity_allocation: 300
mode: shadow
venues:
  binance:
    type: ccxt
    exchange: binance
    testnet: {testnet}
risk:
  allowlist:
    binance: [BTC/USDT]
"""


def _profile(*, testnet: bool = False, keys: bool = True) -> None:
    paths = init_profile("live").paths
    paths.config.write_text(CONFIG.format(testnet=str(testnet).lower()), encoding="utf-8")
    if keys:
        paths.env.write_text("BINANCE_API_KEY=k\nBINANCE_API_SECRET=s\n", encoding="utf-8")
        os.chmod(paths.env, 0o600)


def _checks(fake: FakeBinance) -> dict[str, tuple[str, str]]:
    report = run_doctor("live", live=True, client_factory=lambda _c, _s: fake)
    return {c.name: (c.status, c.detail) for c in report.checks if c.name.startswith("binance")}


def test_live_checks_report_keys_withdrawals_and_stops() -> None:
    _profile()

    checks = _checks(FakeBinance())

    assert checks["binance:venue_clock"][0] == "ok"
    assert checks["binance:venue_keys"][0] == "ok"
    assert checks["binance:withdraw_permission"] == ("ok", "API key has no withdrawal permission")
    assert checks["binance:stop:BTC/USDT"][0] == "ok"


def test_withdraw_enabled_key_fails() -> None:
    _profile()
    fake = FakeBinance()
    fake.withdrawals = True

    status, detail = _checks(fake)["binance:withdraw_permission"]

    assert status == "fail"
    assert "can withdraw" in detail


def test_unverifiable_withdrawals_need_acknowledgement_except_on_testnet() -> None:
    fake = FakeBinance()
    fake.withdrawals = None
    _profile()
    assert _checks(fake)["binance:withdraw_permission"][0] == "fail"


def test_testnet_skips_the_withdraw_check_with_a_note() -> None:
    _profile(testnet=True)
    fake = FakeBinance()
    fake.withdrawals = None

    status, detail = _checks(fake)["binance (testnet):withdraw_permission"]

    assert status == "ok"
    assert "testnet" in detail


def test_unreachable_venue_points_at_the_network_path() -> None:
    _profile()
    fake = FakeBinance()
    fake.fail_next = ccxt.NetworkError("dns failure")

    status, detail = _checks(fake)["binance:venue_connectivity"]

    assert status == "fail"
    assert "network" in detail


def test_clock_skew_warns_and_missing_keys_fail() -> None:
    _profile()
    fake = FakeBinance()
    fake.skew_ms = 5000
    assert _checks(fake)["binance:venue_clock"][0] == "warn"

    _profile_no_keys()
    report = run_doctor("live2", live=True, client_factory=lambda _c, _s: FakeBinance())
    assert any(c.name == "binance:keys" and c.status == "fail" for c in report.checks)


def _profile_no_keys() -> None:
    paths = init_profile("live2").paths
    paths.config.write_text(CONFIG.format(testnet="false"), encoding="utf-8")


def test_without_live_flag_doctor_stays_offline() -> None:
    _profile()

    def explode(*_a: object) -> FakeBinance:
        raise AssertionError("doctor touched the network")

    report = run_doctor("live", client_factory=explode)  # type: ignore[arg-type]
    assert not any(c.name.startswith("binance") for c in report.checks)
