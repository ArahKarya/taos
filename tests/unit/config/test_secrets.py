import os
from pathlib import Path

import pytest

from taos.config.schema import TaosConfig
from taos.config.secrets import (
    KNOWN_SECRETS,
    MissingSecretError,
    Secrets,
    SecretsError,
    check_env_permissions,
    load_secrets,
    required_secrets,
)
from taos.obs import logging as obs_logging

FAKE_KEY = "sk-ant-FAKE-value-for-tests-0001"


def _env(tmp_path: Path, text: str, mode: int = 0o600) -> Path:
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)
    return path


def test_known_secret_names() -> None:
    assert set(KNOWN_SECRETS) == {
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "BINANCE_API_KEY",
        "BINANCE_API_SECRET",
        "TELEGRAM_BOT_TOKEN",
        "GITHUB_TOKEN",
        "BRAVE_API_KEY",
        "HYPERLIQUID_ACCOUNT_ADDRESS",
        "HYPERLIQUID_API_WALLET_KEY",
        "SOLANA_RPC_URL",  # F7-3 review M4: URL RPC berkunci penyedia
        "HEARTBEAT_URL",  # FR-SCH-06: URL ping dead-man memuat token
        "WEBHOOK_SECRET",  # B54: rahasia HMAC webhook masuk
    }


def test_loads_values_and_get_returns_them(tmp_path: Path) -> None:
    secrets = load_secrets(_env(tmp_path, f"ANTHROPIC_API_KEY={FAKE_KEY}\nBINANCE_API_KEY=\n"))

    assert secrets.get("ANTHROPIC_API_KEY") == FAKE_KEY
    assert secrets.has("ANTHROPIC_API_KEY")
    assert not secrets.has("BINANCE_API_KEY")  # kosong = tidak tersedia
    assert secrets.available() == frozenset({"ANTHROPIC_API_KEY"})


def test_missing_secret_error_names_key_only(tmp_path: Path) -> None:
    secrets = load_secrets(_env(tmp_path, f"ANTHROPIC_API_KEY={FAKE_KEY}\n"))

    with pytest.raises(MissingSecretError, match="TELEGRAM_BOT_TOKEN") as exc_info:
        secrets.get("TELEGRAM_BOT_TOKEN")
    assert FAKE_KEY not in str(exc_info.value)


def test_unknown_secret_name_is_rejected_on_get(tmp_path: Path) -> None:
    secrets = load_secrets(_env(tmp_path, ""))

    with pytest.raises(KeyError, match="NOT_A_SECRET"):
        secrets.get("NOT_A_SECRET")


def test_values_never_appear_in_repr_or_str(tmp_path: Path) -> None:
    secrets = load_secrets(_env(tmp_path, f"ANTHROPIC_API_KEY={FAKE_KEY}\n"))

    assert FAKE_KEY not in repr(secrets)
    assert FAKE_KEY not in str(secrets)
    assert "ANTHROPIC_API_KEY" in repr(secrets)


def test_loaded_values_are_registered_for_redaction(tmp_path: Path) -> None:
    load_secrets(_env(tmp_path, f"ANTHROPIC_API_KEY={FAKE_KEY}\n"))

    assert obs_logging.redact(f"key={FAKE_KEY}") == f"key={obs_logging.REDACTED}"


def test_unknown_keys_in_env_are_rejected(tmp_path: Path) -> None:
    path = _env(tmp_path, "MODE=live\nANTHROPIC_API_KEY=x\n")

    with pytest.raises(SecretsError, match="MODE") as exc_info:
        load_secrets(path)
    assert "config.yaml" in str(exc_info.value)


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o660, 0o666])
def test_loose_permissions_are_rejected(tmp_path: Path, mode: int) -> None:
    path = _env(tmp_path, f"ANTHROPIC_API_KEY={FAKE_KEY}\n", mode)

    with pytest.raises(SecretsError, match="600") as exc_info:
        load_secrets(path)
    assert FAKE_KEY not in str(exc_info.value)


def test_stricter_permissions_are_accepted(tmp_path: Path) -> None:
    path = _env(tmp_path, "", 0o400)

    check_env_permissions(path)


def test_missing_env_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(SecretsError, match="not found"):
        load_secrets(tmp_path / ".env")


def test_environment_variables_are_not_modified(tmp_path: Path) -> None:
    before = dict(os.environ)

    load_secrets(_env(tmp_path, f"ANTHROPIC_API_KEY={FAKE_KEY}\n"))

    assert dict(os.environ) == before


def test_secrets_object_is_immutable(tmp_path: Path) -> None:
    secrets = load_secrets(_env(tmp_path, ""))

    with pytest.raises(AttributeError):
        secrets.extra = 1  # type: ignore[attr-defined]


def test_empty_secrets_object() -> None:
    assert Secrets.empty().available() == frozenset()


def test_required_secrets_for_default_config() -> None:
    assert required_secrets(TaosConfig()) == frozenset({"ANTHROPIC_API_KEY"})


def test_required_secrets_follow_config() -> None:
    config = TaosConfig.model_validate(
        {
            "venues": {"binance": {"type": "ccxt", "exchange": "binance", "market": "spot"}},
            "gateway": {"telegram": {"allowed_user_ids": [123]}},
        }
    )

    assert required_secrets(config) == frozenset(
        {"ANTHROPIC_API_KEY", "BINANCE_API_KEY", "BINANCE_API_SECRET", "TELEGRAM_BOT_TOKEN"}
    )


def test_required_secrets_for_hyperliquid() -> None:
    venue = {"type": "ccxt", "exchange": "hyperliquid", "market": "perp", "testnet": True}
    config = TaosConfig.model_validate({"base_currency": "USDC", "venues": {"hl": venue}})

    assert required_secrets(config) == frozenset(
        {"ANTHROPIC_API_KEY", "HYPERLIQUID_ACCOUNT_ADDRESS", "HYPERLIQUID_API_WALLET_KEY"}
    )


def test_hyperliquid_key_registered_without_prefix_and_in_any_case(tmp_path: Path) -> None:
    key = "0x" + "ab12" * 16  # bentuk kunci, bukan kunci sungguhan
    bare = key.removeprefix("0x")
    secrets = load_secrets(_env(tmp_path, f"HYPERLIQUID_API_WALLET_KEY={key}\n"))

    assert bare not in f"{secrets!r} {secrets!s}"
    # Registri (bukan hanya pola umum) mengenali bentuk tanpa 0x dan huruf besar.
    assert obs_logging.registered_secret_count() >= 3
    assert bare not in obs_logging.redact(f"k={bare}-x")
    assert bare.upper() not in obs_logging.redact(f"k={bare.upper()}-x")


# --- perbaikan review: nama kunci asing bisa berupa rahasia yang ditempel ------------------


def test_bare_secret_line_is_never_echoed(tmp_path: Path) -> None:
    pasted = "sk-ant-api03-PASTEDSECRETPASTEDSECRET"
    path = _env(tmp_path, f"{pasted}\n")

    with pytest.raises(SecretsError) as exc_info:
        load_secrets(path)

    assert pasted not in str(exc_info.value)
    assert "1 line" in str(exc_info.value)


def test_long_uppercase_unknown_name_is_not_echoed(tmp_path: Path) -> None:
    token = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789ABCD"
    path = _env(tmp_path, f"{token}=x\n")

    with pytest.raises(SecretsError) as exc_info:
        load_secrets(path)

    assert token not in str(exc_info.value)


def test_values_of_rejected_lines_are_registered_for_redaction(tmp_path: Path) -> None:
    pasted = "sk-ant-api03-PASTEDSECRETPASTEDSECRET"
    path = _env(tmp_path, f"{pasted}\nMODE=hidden-value-123\n")

    with pytest.raises(SecretsError):
        load_secrets(path)

    assert obs_logging.redact(pasted) == obs_logging.REDACTED
    assert obs_logging.redact("hidden-value-123") == obs_logging.REDACTED


def test_fallback_provider_secret_is_required() -> None:
    config = TaosConfig.model_validate(
        {"llm": {"fallback": {"provider": "openai_compat", "model": "gpt-x"}}}
    )

    assert required_secrets(config) == frozenset({"ANTHROPIC_API_KEY", "OPENAI_API_KEY"})
