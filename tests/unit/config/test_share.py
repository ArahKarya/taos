"""U3 (B60): daemon menjaga berkas baca profil yang dibagi di 0640/2750; selain itu tetap privat."""

import logging
import os
import stat
from pathlib import Path

import pytest

from taos.config.profile import ProfilePaths
from taos.config.share import is_shared, keep_mode, share_profile
from taos.obs.logging import configure_logging, shutdown_logging


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


def _profile(tmp_path: Path, *, shared: bool) -> ProfilePaths:
    root = tmp_path / "p"
    root.mkdir()
    root.chmod(0o2750 if shared else 0o700)
    for name in ("config.yaml", "trades.db", "trades.db-wal", ".env", "market.duckdb", "run.lock"):
        (root / name).write_text("x")
        (root / name).chmod(0o600)
    skill = root / "skills" / "ema"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("x")
    (root / "skills" / ".backup").mkdir()
    return ProfilePaths(name="p", root=root)


def test_shared_profile_gets_group_read_except_secrets(tmp_path: Path) -> None:
    paths = _profile(tmp_path, shared=True)

    assert share_profile(paths) is True

    for name in ("config.yaml", "trades.db", "trades.db-wal", "run.lock"):
        assert _mode(paths.root / name) == 0o640, name
    assert _mode(paths.root / ".env") == 0o600
    assert _mode(paths.root / "market.duckdb") == 0o600
    assert _mode(paths.skills) == 0o2750
    assert _mode(paths.skills / "ema" / "SKILL.md") == 0o640
    assert _mode(paths.skills / ".backup") != 0o2750  # folder tersembunyi tetap privat


def test_unshared_profile_is_untouched(tmp_path: Path) -> None:
    paths = _profile(tmp_path, shared=False)

    assert share_profile(paths) is False
    assert _mode(paths.root / "config.yaml") == 0o600
    assert not is_shared(paths.root)


def test_symlink_is_never_followed(tmp_path: Path) -> None:
    paths = _profile(tmp_path, shared=True)
    secret = tmp_path / "outside.key"
    secret.write_text("k")
    secret.chmod(0o600)
    (paths.root / "config.yaml").unlink()
    (paths.root / "config.yaml").symlink_to(secret)

    share_profile(paths)

    assert _mode(secret) == 0o600


def test_keep_mode_follows_directory(tmp_path: Path) -> None:
    paths = _profile(tmp_path, shared=True)
    target = paths.skills / "ema" / "SKILL.md"
    target.chmod(0o600)
    paths.skills.chmod(0o2750)
    (paths.skills / "ema").chmod(0o2750)

    keep_mode(target, target.parent)

    assert _mode(target) == 0o640


def test_logs_in_shared_profile_are_group_readable_and_survive_rotation(tmp_path: Path) -> None:
    paths = _profile(tmp_path, shared=True)
    configure_logging(paths.logs, max_bytes=200, backup_count=2)
    try:
        logger = logging.getLogger("taos.test.share")
        for index in range(20):
            logger.info("line %s %s", index, "x" * 40)  # memaksa rotasi
    finally:
        shutdown_logging()

    assert _mode(paths.logs) == 0o2750
    assert (paths.logs / "taos.log.1").exists()
    assert _mode(paths.logs / "taos.log") == 0o640
    assert _mode(paths.logs / "taos.log.1") == 0o640


def test_logs_in_private_profile_stay_private(tmp_path: Path) -> None:
    paths = _profile(tmp_path, shared=False)
    configure_logging(paths.logs, max_bytes=200, backup_count=2)
    try:
        for index in range(20):
            logging.getLogger("taos.test.share").info("line %s %s", index, "x" * 40)
    finally:
        shutdown_logging()

    assert _mode(paths.logs) == 0o700
    assert _mode(paths.logs / "taos.log") == 0o600


def _restrict_suid_sgid(monkeypatch: pytest.MonkeyPatch) -> None:
    """Meniru `RestrictSUIDSGID=yes` (taos-run@.service, seccomp): chmod yang membawa bit setgid
    ditolak EPERM, bahkan bila bit itu sudah terpasang."""
    real = os.chmod

    def chmod(path: object, mode: int, *args: object, **kwargs: object) -> None:
        if mode & (stat.S_ISUID | stat.S_ISGID):
            raise PermissionError(1, "Operation not permitted", str(path))
        real(path, mode, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "chmod", chmod)


def test_logging_starts_under_restrict_suid_sgid_in_a_provisioned_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Gladi Linux: setelah provisi (logs/ 2750 milik taos) `taos run` crash di
    # configure_logging (log_dir.chmod(0o2750) -> EPERM dari seccomp) dan tidak bisa start.
    paths = _profile(tmp_path, shared=True)
    paths.logs.mkdir()
    paths.logs.chmod(0o2750)
    _restrict_suid_sgid(monkeypatch)

    configure_logging(paths.logs)
    try:
        logging.getLogger("taos.test.share").info("hello")
    finally:
        shutdown_logging()

    assert _mode(paths.logs) == 0o2750
    assert _mode(paths.logs / "taos.log") == 0o640


def test_setgid_is_never_cleared_when_it_cannot_be_rewritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # chmod tanpa bit setgid menghapus setgid folder; lebih baik izin lama tetap daripada folder
    # bersama kehilangan setgid (berkas baru di dalamnya lalu tidak bergrup taos-ui).
    paths = _profile(tmp_path, shared=True)
    paths.skills.chmod(0o2700)
    _restrict_suid_sgid(monkeypatch)

    share_profile(paths)

    assert _mode(paths.skills) & stat.S_ISGID
