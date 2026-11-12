"""U5 (B63): penulis `mode:` atomik + backup, dipakai CLI dan daemon."""

import os
from datetime import UTC, datetime, timedelta

import pytest

from taos.config.loader import ConfigError
from taos.config.profile import init_profile
from taos.promotion import config_write
from taos.promotion.config_write import BACKUP_DIR, KEEP_BACKUPS, mode_text, write_mode

AT = datetime(2026, 11, 20, 5, 6, 7, tzinfo=UTC)
CONFIG = (
    "# komentar\nmode: shadow  # sekarang\nequity_allocation: 300\n"
    "venues:\n  binance: {type: ccxt, exchange: binance, testnet: true}\n"
    "risk:\n  allowlist:\n    binance: [BTC/USDT]\n"
)


def test_mode_text_only_changes_the_value() -> None:
    assert mode_text(CONFIG, "live_micro") == CONFIG.replace("shadow", "live_micro")
    assert mode_text("equity_allocation: 1\n", "shadow") == "mode: shadow\nequity_allocation: 1\n"


def test_write_keeps_permissions_and_backs_up_the_original() -> None:
    paths = init_profile("p1").paths
    paths.config.write_text(CONFIG, encoding="utf-8")
    paths.config.chmod(0o640)

    name = write_mode(paths, "live_micro", now=AT)

    assert name == "config.yaml.20261120T050607Z"
    assert paths.config.read_text(encoding="utf-8") == mode_text(CONFIG, "live_micro")
    assert paths.config.stat().st_mode & 0o777 == 0o640
    backup = paths.root / BACKUP_DIR / name
    assert backup.read_text(encoding="utf-8") == CONFIG
    assert backup.stat().st_mode & 0o777 == 0o600
    assert (paths.root / BACKUP_DIR).stat().st_mode & 0o777 == 0o700
    assert not [p for p in paths.root.iterdir() if p.name.endswith(".tmp")]


def test_an_invalid_result_writes_nothing() -> None:
    paths = init_profile("p2").paths
    paths.config.write_text("mode: shadow\nequity_allocation: 300\n", encoding="utf-8")

    with pytest.raises(ConfigError):
        write_mode(paths, "not-a-mode", now=AT)

    assert paths.config.read_text(encoding="utf-8") == "mode: shadow\nequity_allocation: 300\n"
    assert not (paths.root / BACKUP_DIR).exists()


def test_a_failed_replace_leaves_the_old_config(monkeypatch: pytest.MonkeyPatch) -> None:
    paths = init_profile("p3").paths
    paths.config.write_text(CONFIG, encoding="utf-8")

    def boom(_src: object, _dst: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(config_write.os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        write_mode(paths, "live_micro", now=AT)

    assert paths.config.read_text(encoding="utf-8") == CONFIG
    assert not [p for p in paths.root.iterdir() if p.name.endswith(".tmp")]


def test_backups_are_pruned_to_the_newest() -> None:
    paths = init_profile("p4").paths
    paths.config.write_text(CONFIG, encoding="utf-8")
    for i in range(KEEP_BACKUPS + 3):
        write_mode(paths, "shadow" if i % 2 else "live_micro", now=AT + timedelta(seconds=i))
        os.utime(paths.root / BACKUP_DIR, None)

    assert len(list((paths.root / BACKUP_DIR).iterdir())) == KEEP_BACKUPS


def test_same_second_backups_do_not_overwrite_each_other() -> None:
    paths = init_profile("p5").paths
    paths.config.write_text(CONFIG, encoding="utf-8")

    first = write_mode(paths, "live_micro", now=AT)
    second = write_mode(paths, "shadow", now=AT)

    assert first != second
    assert (paths.root / BACKUP_DIR / first).read_text(encoding="utf-8") == CONFIG
