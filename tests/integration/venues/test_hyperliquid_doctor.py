"""`taos doctor` untuk profil Hyperliquid testnet (F6L-2) dengan info tiruan: tanpa jaringan."""

import json
import os

from taos.config.profile import init_profile
from taos.config.schema import VenueConfig
from taos.doctor import render_table, report_to_dict, run_doctor
from taos.venues.hyperliquid_setup import PostInfo
from tests.unit.venues.hl_fakes import FakeInfo, address_of, key_leaked, throwaway_key

CONFIG = """mode: live_micro
base_currency: USDC
equity_allocation: 300
venues:
  hl:
    type: ccxt
    exchange: hyperliquid
    market: perp
    testnet: true
risk:
  allowlist:
    hl: [BTC/USDC:USDC]
"""


def _profile(name: str = "hl", *, key: str | None, account: str | None) -> None:
    paths = init_profile(name).paths
    paths.config.write_text(CONFIG, encoding="utf-8")
    # Tanpa kunci LLM: `--live` lalu melewati cek endpoint LLM (tidak ada jaringan di test).
    lines: list[str] = []
    if account is not None:
        lines.append(f"HYPERLIQUID_ACCOUNT_ADDRESS={account}")
    if key is not None:
        lines.append(f"HYPERLIQUID_API_WALLET_KEY={key}")
    paths.env.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(paths.env, 0o600)


def _factory(info: FakeInfo) -> "tuple[list[VenueConfig], object]":
    seen: list[VenueConfig] = []

    def make(config: VenueConfig) -> PostInfo:
        seen.append(config)
        return info

    return seen, make


def test_offline_doctor_reports_secret_names_only_and_never_calls_the_venue() -> None:
    key, account = throwaway_key(), address_of(throwaway_key())
    _profile(key=key, account=account)
    info = FakeInfo(account, address_of(key))
    seen, make = _factory(info)

    report = run_doctor("hl", hl_info_factory=make)  # type: ignore[arg-type]

    wallet = {c.name: c for c in report.checks}["hl:api_wallet"]
    assert wallet.status == "ok"
    assert "HYPERLIQUID_ACCOUNT_ADDRESS" in wallet.detail
    assert "HYPERLIQUID_API_WALLET_KEY" in wallet.detail
    assert "differs from the account" in wallet.detail
    assert seen == []
    assert info.calls == []
    leaked = key_leaked(key, render_table(report) + json.dumps(report_to_dict(report)))
    assert not leaked, "private key appeared in doctor output"


def test_live_doctor_reports_agent_wallet_and_live_checks() -> None:
    key, account = throwaway_key(), address_of(throwaway_key())
    _profile(key=key, account=account)
    seen, make = _factory(FakeInfo(account, address_of(key)))

    report = run_doctor("hl", live=True, hl_info_factory=make)  # type: ignore[arg-type]

    checks = {c.name: (c.status, c.detail) for c in report.checks if c.name.startswith("hl")}
    assert checks["hl (testnet):venue_connectivity"][0] == "ok"
    assert checks["hl (testnet):asset:BTC/USDC:USDC"][0] == "ok"
    assert checks["hl (testnet):account"][0] == "ok"
    assert checks["hl (testnet):agent_wallet"][0] == "ok"
    assert [c.testnet for c in seen] == [True]
    leaked = key_leaked(key, render_table(report) + json.dumps(report_to_dict(report)))
    assert not leaked, "private key appeared in doctor output"


def test_live_doctor_fails_an_unregistered_or_main_wallet() -> None:
    key, account = throwaway_key(), address_of(throwaway_key())
    _profile(key=key, account=account)
    _seen, make = _factory(FakeInfo(account, address_of(key), registered=False))
    report = run_doctor("hl", live=True, hl_info_factory=make)  # type: ignore[arg-type]
    assert not report.ok
    assert {c.name: c.status for c in report.checks}["hl (testnet):agent_wallet"] == "fail"

    main = throwaway_key()
    _profile("hlmain", key=main, account=address_of(main))
    _seen, make = _factory(FakeInfo(address_of(main), address_of(main)))
    report = run_doctor("hlmain", live=True, hl_info_factory=make)  # type: ignore[arg-type]
    detail = {c.name: c.detail for c in report.checks}["hl (testnet):agent_wallet"]
    assert "main account" in detail
    leaked = key_leaked(main, render_table(report))
    assert not leaked, "private key appeared in doctor output"


def test_live_doctor_with_missing_secrets_fails_before_any_request() -> None:
    _profile(key=None, account=address_of(throwaway_key()))
    info = FakeInfo(address_of(throwaway_key()), address_of(throwaway_key()))
    _seen, make = _factory(info)

    report = run_doctor("hl", live=True, hl_info_factory=make)  # type: ignore[arg-type]

    keys = {c.name: c for c in report.checks}["hl:keys"]
    assert keys.status == "fail"
    assert "HYPERLIQUID_API_WALLET_KEY" in keys.detail
    assert info.calls == []


def test_offline_doctor_flags_a_main_account_key_without_network() -> None:
    main = throwaway_key()
    _profile(key=main, account=address_of(main))

    report = run_doctor("hl")

    wallet = {c.name: c for c in report.checks}["hl:api_wallet"]
    assert wallet.status == "fail"
    assert "main account" in wallet.detail
    assert not report.ok
