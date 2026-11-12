"""U4a (B61): tulis atomik + backup terbatas, edit `.env`, dan bentuk nilai rahasia."""

import os
import stat
from pathlib import Path

import pytest
from dotenv import dotenv_values

from taos.config.secrets import KNOWN_SECRETS
from taos.settings import envfile
from taos.settings.files import (
    BACKUP_DIR,
    SettingsWriteError,
    atomic_replace,
    backup,
    file_hash,
    restore,
)
from taos.settings.secretfmt import FEATURES, FORMATS, SecretFormatError, check_value

BINANCE = "A" * 32 + "b" * 32
PLANT = "PLANTED" + "z9" * 30


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_atomic_replace_keeps_mode_and_refuses_symlinks(tmp_path: Path) -> None:
    target = tmp_path / "config.yaml"
    target.write_text("a: 1\n")
    target.chmod(0o640)

    atomic_replace(target, b"a: 2\n")

    assert target.read_bytes() == b"a: 2\n"
    assert _mode(target) == 0o640
    assert [p.name for p in tmp_path.iterdir()] == ["config.yaml"]  # tanpa sisa tmp
    link = tmp_path / "link.yaml"
    link.symlink_to(target)
    with pytest.raises(SettingsWriteError):
        atomic_replace(link, b"x")


def test_backups_are_private_and_bounded(tmp_path: Path) -> None:
    target = tmp_path / "config.yaml"
    target.write_text("v: 0\n")
    names = [backup(target, f"v: {i}\n".encode()) for i in range(25)]

    folder = tmp_path / BACKUP_DIR
    assert _mode(folder) == 0o700
    kept = sorted(p.name for p in folder.iterdir())
    assert len(kept) == 20
    assert kept == sorted(names)[-20:]
    assert all(_mode(folder / n) == 0o600 for n in kept)
    restore(target, names[-1])
    assert target.read_text() == "v: 24\n"
    with pytest.raises(SettingsWriteError):
        restore(target, "../../etc/passwd")


def _env_backups(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / BACKUP_DIR).glob(".env.*"))


def test_env_backups_keep_at_most_two_versions(tmp_path: Path) -> None:
    """Review L4: kunci lama (yang dirotasi) tidak menumpuk di backup."""
    env = tmp_path / ".env"
    env.write_text(f"BINANCE_API_KEY={'C' * 64}\n")
    env.chmod(0o600)
    for n in range(5):
        envfile.edit(env, "BINANCE_API_KEY", str(n) * 64)

    assert len(_env_backups(tmp_path)) == 2


def test_unset_scrubs_the_secret_from_every_env_backup(tmp_path: Path) -> None:
    """Review L4: tidak ada backup yang masih memuat rahasia yang sudah di-unset."""
    env = tmp_path / ".env"
    env.write_text(f"# kunci\nBINANCE_API_KEY={PLANT}\nGITHUB_TOKEN=ghp_{'a' * 36}\n")
    env.chmod(0o600)
    envfile.edit(env, "GITHUB_TOKEN", "ghp_" + "b" * 36)  # backup memuat PLANT
    envfile.edit(env, "BINANCE_API_KEY", None)

    backups = _env_backups(tmp_path)
    assert backups
    for path in backups:
        text = path.read_text()
        assert PLANT not in text
        assert "BINANCE_API_KEY" not in text
        assert "GITHUB_TOKEN" in text  # baris lain tetap
        assert _mode(path) == 0o600


def test_env_edit_keeps_other_lines_and_mode(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("# kunci\nANTHROPIC_API_KEY=old\nBINANCE_API_KEY=\n")
    env.chmod(0o600)

    before, name = envfile.edit(env, "BINANCE_API_KEY", BINANCE)

    assert before is False
    assert name is not None
    assert _mode(env) == 0o600
    values = dotenv_values(env)
    assert values["BINANCE_API_KEY"] == BINANCE
    assert values["ANTHROPIC_API_KEY"] == "old"
    assert env.read_text().startswith("# kunci\n")
    assert envfile.status(env)["BINANCE_API_KEY"] is True
    assert envfile.edit(env, "BINANCE_API_KEY", None)[0] is True
    assert "BINANCE_API_KEY" not in env.read_text()
    assert envfile.edit(env, "GITHUB_TOKEN", None) == (False, None)  # tidak ada = tidak ditulis


def test_formats_cover_every_known_secret_in_order() -> None:
    assert tuple(FORMATS) == KNOWN_SECRETS
    assert set(FEATURES) == set(KNOWN_SECRETS)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("BINANCE_API_KEY", "short"),
        ("BINANCE_API_KEY", BINANCE + "\nOPENAI_API_KEY=x"),
        ("BINANCE_API_KEY", "A" * 63 + "="),
        ("ANTHROPIC_API_KEY", "sk-ant-" + "x" * 30 + "'"),
        ("ANTHROPIC_API_KEY", "nope-" + "x" * 30),
        ("TELEGRAM_BOT_TOKEN", "123:abc"),
        ("HEARTBEAT_URL", "http://example.com/ping"),
        ("HEARTBEAT_URL", "https://user:pw@example.com/"),
        ("SOLANA_RPC_URL", "https://rpc.example.com/a=b"),
        ("WEBHOOK_SECRET", "x" * 31),
        ("HYPERLIQUID_ACCOUNT_ADDRESS", "0x" + "g" * 40),
        ("NOT_A_SECRET", "x" * 40),
    ],
)
def test_bad_values_are_refused_without_echoing_them(name: str, value: str) -> None:
    with pytest.raises(SecretFormatError) as caught:
        check_value(name, value)
    assert value not in str(caught.value)
    assert "PLANTED" not in str(caught.value)


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "api.localhost",
        "printer.local",
        "db.internal",
        "nas.home.arpa",
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.9",
        "192.168.1.1",
        "169.254.169.254",
        "0.0.0.0",  # noqa: S104 - alamat yang DITOLAK
        "100.64.0.1",
        "2130706433",
        "0x7f000001",
        "0177.0.0.1",
        "127.1",
        "[::1]",
        "[fd00::1]",
        "[fe80::1]",
        "[::ffff:127.0.0.1]",
    ],
)
@pytest.mark.parametrize("name", ["HEARTBEAT_URL", "SOLANA_RPC_URL"])
def test_url_secrets_refuse_private_and_loopback_hosts(name: str, host: str) -> None:
    """Review L3: URL rahasia tidak boleh menunjuk ke jaringan lokal/metadata (SSRF dari daemon)."""
    with pytest.raises(SecretFormatError):
        check_value(name, f"https://{host}/ping")


def test_good_values() -> None:
    check_value("HEARTBEAT_URL", "https://hc-ping.com/abc-123")
    check_value("HEARTBEAT_URL", "https://93.184.216.34/ping")  # IP publik literal boleh
    check_value("BINANCE_API_KEY", BINANCE)
    check_value("ANTHROPIC_API_KEY", "sk-ant-api03-" + "x" * 40)
    check_value("TELEGRAM_BOT_TOKEN", "123456:" + "A" * 35)
    check_value("SOLANA_RPC_URL", "https://mainnet.helius-rpc.com/?api-key=abc-123")
    check_value("HYPERLIQUID_API_WALLET_KEY", "0x" + "a" * 64)
    check_value("WEBHOOK_SECRET", "s" * 40)
    check_value("GITHUB_TOKEN", "ghp_" + "a" * 36)


def test_file_hash_is_sha256(tmp_path: Path) -> None:
    assert len(file_hash(b"x")) == 64
    assert os.sep not in file_hash(b"x")
