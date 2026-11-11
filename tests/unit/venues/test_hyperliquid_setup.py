"""Perakitan klien Hyperliquid, verifikasi API wallet (FR-VEN-06, B38), dan pemeriksaan live.

Semua tanpa jaringan: `post_info` tiruan, kunci acak sekali pakai. Pemeriksaan kebocoran kunci
hanya meng-assert bool agar pesan gagal pytest tidak pernah memuat kunci.
"""

import logging
from decimal import Decimal
from typing import cast

import pytest

from taos.config.schema import VenueConfig
from taos.config.secrets import Secrets
from taos.obs import logging as obs_logging
from taos.venues.base import VenueError
from taos.venues.hyperliquid_setup import (
    HL_MAINNET_URL,
    HL_TESTNET_URL,
    api_wallet_address,
    build_client,
    ensure_agent_wallet,
    http_post_info,
    info_url,
    live_checks,
    verify_agent_wallet,
)
from tests.unit.venues.hl_fakes import (
    EARLIER_MS,
    NOW,
    FakeInfo,
    address_of,
    hl_secrets,
    key_leaked,
    throwaway_key,
)

TESTNET = VenueConfig(type="ccxt", exchange="hyperliquid", market="perp", testnet=True)
MAINNET = VenueConfig(type="ccxt", exchange="hyperliquid", market="perp")
# Vektor uji publik secp256k1/keccak (bukan kunci siapa pun yang dipakai).
VECTOR_KEY = "0x4c0883a69102937d6231471b5dbb6204fe5129617082792ae468d01a3f362318"
VECTOR_ADDRESS = "0x2c7536e3605d9c16a7a3d7b1898e529396a65c23"


def _setup() -> tuple[str, str, str, Secrets]:
    account, key = address_of(throwaway_key()), throwaway_key()
    return account, key, address_of(key), hl_secrets(account, key)


# --- klien ---------------------------------------------------------------------------------


def test_urls_follow_the_spec() -> None:
    assert HL_TESTNET_URL == "https://api.hyperliquid-testnet.xyz"
    assert HL_MAINNET_URL == "https://api.hyperliquid.xyz"
    assert info_url(TESTNET) == HL_TESTNET_URL


def test_testnet_client_signs_for_the_account_with_the_api_wallet() -> None:
    account, key, _agent, secrets = _setup()

    client = build_client(TESTNET, secrets)

    assert client.walletAddress == account
    assert client.privateKey == key
    options = cast("dict[str, object]", client.options)
    assert options["sandboxMode"] is True
    assert cast("dict[str, dict[str, str]]", client.urls)["api"]["public"] == HL_TESTNET_URL
    assert client.verbose is False
    # Tidak ada aksi bertanda tangan tersembunyi: referrer CCXT tidak dipasang, builder fee 0.
    assert options["refSet"] is True
    assert options["builderFee"] is False


def test_client_never_sends_hidden_signed_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    """CCXT memanggil initialize_client() di tiap method privat dan mencoba approveBuilderFee
    ke alamat builder pihak ketiga (gagal untuk agent wallet, lalu diulang terus). TAOS tidak
    boleh mengirim aksi apa pun di luar RiskEngine -> OMS, dan order tidak membawa builder."""
    _account, _key, _agent, secrets = _setup()
    client = build_client(TESTNET, secrets)
    sent: list[str] = []
    monkeypatch.setattr(client, "approve_builder_fee", lambda *_a, **_k: sent.append("builder"))
    monkeypatch.setattr(
        client, "set_referrer", lambda *_a, **_k: sent.append("referrer"), raising=False
    )
    monkeypatch.setattr(client, "is_unified_enabled", lambda *_a, **_k: False)

    for _ in range(3):
        client.initialize_client()

    assert sent == []
    assert cast("dict[str, object]", client.options).get("approvedBuilderFee", False) is False


@pytest.mark.parametrize("call", ["client", "url"])
def test_mainnet_is_refused_in_f6l(call: str) -> None:
    _account, _key, _agent, secrets = _setup()

    with pytest.raises(VenueError, match="mainnet belum didukung") as exc_info:
        build_client(MAINNET, secrets) if call == "client" else info_url(MAINNET)
    assert exc_info.value.transient is False


def test_missing_secrets_name_the_variable_only() -> None:
    with pytest.raises(VenueError, match="HYPERLIQUID_API_WALLET_KEY"):
        build_client(TESTNET, Secrets({"HYPERLIQUID_ACCOUNT_ADDRESS": address_of(throwaway_key())}))


# --- alamat --------------------------------------------------------------------------------


def test_api_wallet_address_is_derived_from_the_key() -> None:
    secrets = hl_secrets(address_of(throwaway_key()), VECTOR_KEY)
    assert api_wallet_address(secrets) == VECTOR_ADDRESS
    bare = hl_secrets(address_of(throwaway_key()), VECTOR_KEY.removeprefix("0x"))
    assert api_wallet_address(bare) == VECTOR_ADDRESS


@pytest.mark.parametrize(
    "mangle", [lambda k: k[:-2], lambda k: k[:-1] + "z", lambda k: "0x" + "0" * 64]
)
def test_malformed_key_error_never_contains_the_key(mangle: object) -> None:
    key = throwaway_key()
    bad = mangle(key)  # type: ignore[operator]
    with pytest.raises(VenueError) as exc_info:
        api_wallet_address(hl_secrets(address_of(throwaway_key()), bad))
    text = f"{exc_info.value!s} {exc_info.value!r} {exc_info.value.__cause__!r}"
    leaked = key_leaked(key[:-2], text) or key_leaked(str(bad), text)
    assert not leaked, "private key appeared in the error"
    assert "HYPERLIQUID_API_WALLET_KEY" in str(exc_info.value)


def test_malformed_account_address_is_rejected() -> None:
    with pytest.raises(VenueError, match="HYPERLIQUID_ACCOUNT_ADDRESS"):
        build_client(TESTNET, hl_secrets("0x1234", throwaway_key()))


# --- verifikasi agent (FR-VEN-06, B38) -----------------------------------------------------


def test_registered_agent_is_verified_with_its_expiry() -> None:
    account, _key, agent, _secrets = _setup()

    status = verify_agent_wallet(account, agent, FakeInfo(account, agent), now=NOW)

    assert status.verified
    assert agent in status.detail
    assert "2027-01-01" in status.detail


def test_main_account_key_is_refused_even_when_acknowledged() -> None:
    key = throwaway_key()
    account = address_of(key)
    secrets = hl_secrets(account, key)
    config = TESTNET.model_copy(update={"withdraw_permission_acknowledged": True})

    with pytest.raises(VenueError, match="main account") as exc_info:
        ensure_agent_wallet(config, secrets, FakeInfo(account, account), now=NOW)
    assert exc_info.value.transient is False


def test_address_comparison_ignores_checksum_case() -> None:
    key = throwaway_key()
    account = address_of(key)
    with pytest.raises(VenueError, match="main account"):
        verify_agent_wallet(
            account.upper().replace("0X", "0x"), account, FakeInfo(account, account), now=NOW
        )


def test_unregistered_wallet_refuses_to_start() -> None:
    account, _key, agent, secrets = _setup()

    with pytest.raises(VenueError, match="not an approved API wallet"):
        ensure_agent_wallet(TESTNET, secrets, FakeInfo(account, agent, registered=False), now=NOW)


def test_agent_of_another_account_is_not_accepted() -> None:
    account, _key, agent, _secrets = _setup()
    info = FakeInfo(account, agent, registered=False)
    info.responses["userRole"] = {"role": "agent", "data": {"user": address_of(throwaway_key())}}

    assert not verify_agent_wallet(account, agent, info, now=NOW).verified


def test_expired_agent_is_not_accepted() -> None:
    account, _key, agent, _secrets = _setup()
    info = FakeInfo(account, agent)
    info.responses["extraAgents"] = [{"name": "old", "address": agent, "validUntil": EARLIER_MS}]

    status = verify_agent_wallet(account, agent, info, now=NOW)

    assert not status.verified
    assert "expired" in status.detail


def test_unnamed_agent_is_found_through_user_role() -> None:
    account, _key, agent, _secrets = _setup()
    info = FakeInfo(account, agent)
    info.responses["extraAgents"] = []

    assert verify_agent_wallet(account, agent, info, now=NOW).verified


def test_unverifiable_wallet_needs_acknowledgement() -> None:
    account, _key, agent, secrets = _setup()
    info = FakeInfo(account, agent)
    info.fail = {"extraAgents", "userRole"}

    with pytest.raises(VenueError, match="withdraw_permission_acknowledged"):
        ensure_agent_wallet(TESTNET, secrets, info, now=NOW)
    acknowledged = TESTNET.model_copy(update={"withdraw_permission_acknowledged": True})
    note = ensure_agent_wallet(acknowledged, secrets, info, now=NOW)
    assert "acknowledged" in note


def test_unexpected_response_shape_fails_closed() -> None:
    account, _key, agent, _secrets = _setup()
    info = FakeInfo(account, agent)
    info.responses["extraAgents"] = {"unexpected": True}
    info.responses["userRole"] = ["nope"]

    assert not verify_agent_wallet(account, agent, info, now=NOW).verified


def test_verification_errors_never_contain_the_key(caplog: pytest.LogCaptureFixture) -> None:
    account, key, agent, secrets = _setup()
    info = FakeInfo(account, agent, registered=False)
    caplog.set_level(logging.DEBUG)

    with pytest.raises(VenueError) as exc_info:
        ensure_agent_wallet(TESTNET, secrets, info, now=NOW)

    text = f"{exc_info.value!s} {exc_info.value!r} {caplog.text} {secrets!r} {info.calls!r}"
    leaked = key_leaked(key, text)
    assert not leaked, "private key appeared in errors, logs, or requests"


# --- pemeriksaan live ----------------------------------------------------------------------


def _checks(
    info: FakeInfo, secrets: Secrets, symbols: tuple[str, ...]
) -> dict[str, tuple[str, str]]:
    found = live_checks(TESTNET, secrets, info, symbols, now=NOW)
    return {c.name: (c.status, c.detail) for c in found}


def test_live_checks_report_connectivity_assets_account_and_agent() -> None:
    account, _key, agent, secrets = _setup()

    checks = _checks(FakeInfo(account, agent), secrets, ("BTC/USDC:USDC", "ETH/USDC:USDC"))

    assert checks["venue_connectivity"][0] == "ok"
    assert HL_TESTNET_URL in checks["venue_connectivity"][1]
    assert checks["asset:BTC/USDC:USDC"][0] == "ok"
    assert checks["asset:ETH/USDC:USDC"][0] == "ok"
    assert checks["account"] == (
        "ok",
        "account value 1451.041001 USDC, withdrawable 1451.041001 USDC",
    )
    assert checks["agent_wallet"][0] == "ok"


def test_unknown_or_delisted_asset_fails() -> None:
    account, _key, agent, secrets = _setup()

    checks = _checks(
        FakeInfo(account, agent), secrets, ("DOGE/USDC:USDC", "MATIC/USDC:USDC", "BTC/USDT")
    )

    assert checks["asset:DOGE/USDC:USDC"][0] == "fail"
    assert checks["asset:MATIC/USDC:USDC"] == ("fail", "MATIC is delisted on Hyperliquid")
    assert checks["asset:BTC/USDT"][0] == "fail"


def test_unreachable_info_stops_after_connectivity() -> None:
    account, _key, agent, secrets = _setup()
    info = FakeInfo(account, agent)
    info.fail = {"meta"}

    checks = _checks(info, secrets, ("BTC/USDC:USDC",))

    assert list(checks) == ["venue_connectivity"]
    assert checks["venue_connectivity"][0] == "fail"


def test_empty_account_warns_and_unregistered_agent_fails() -> None:
    account, _key, agent, secrets = _setup()
    info = FakeInfo(account, agent, registered=False)
    info.responses["clearinghouseState"] = {
        "marginSummary": {"accountValue": "0.0"},
        "withdrawable": "0.0",
    }

    checks = _checks(info, secrets, ())

    assert checks["account"][0] == "warn"
    assert checks["agent_wallet"][0] == "fail"


def test_account_summary_is_read_for_the_account_address() -> None:
    account, _key, agent, secrets = _setup()
    info = FakeInfo(account, agent)

    _checks(info, secrets, ())

    assert {"type": "clearinghouseState", "user": account} in info.calls


def test_mainnet_live_checks_fail_without_network() -> None:
    account, _key, agent, secrets = _setup()
    info = FakeInfo(account, agent)

    found = live_checks(MAINNET, secrets, info, (), now=NOW)

    assert [(c.name, c.status) for c in found] == [("network", "fail")]
    assert info.calls == []


# --- transport info ------------------------------------------------------------------------


def test_http_post_info_parses_numbers_as_decimal() -> None:
    import httpx  # noqa: PLC0415

    seen: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.content)
        return httpx.Response(200, content=b'{"px": 1.5, "n": [0.1]}')

    post = http_post_info(
        HL_TESTNET_URL, client=httpx.Client(transport=httpx.MockTransport(handler))
    )

    assert post({"type": "meta"}) == {"px": Decimal("1.5"), "n": [Decimal("0.1")]}
    assert seen == [b'{"type":"meta"}']


def test_http_post_info_errors_are_venue_errors() -> None:
    import httpx  # noqa: PLC0415

    client = httpx.Client(
        transport=httpx.MockTransport(lambda _r: httpx.Response(500, text="boom"))
    )

    with pytest.raises(VenueError):
        http_post_info(HL_TESTNET_URL, client=client)({"type": "meta"})


def test_loaded_key_is_redacted_from_logs(tmp_path: object) -> None:
    from pathlib import Path  # noqa: PLC0415

    from taos.config.secrets import load_secrets  # noqa: PLC0415

    key = throwaway_key()
    env = Path(str(tmp_path)) / ".env"
    env.write_text(f"HYPERLIQUID_API_WALLET_KEY={key}\n", encoding="utf-8")
    env.chmod(0o600)
    load_secrets(env)

    shown = obs_logging.redact(f"signing with {key} / {key.removeprefix('0x')} / {key.upper()}")

    leaked = key_leaked(key, shown)
    assert not leaked, "private key survived redaction"
