import os
import stat
from pathlib import Path

import pytest
from typer.testing import CliRunner

from taos.cli import app
from taos.config import profile
from taos.config.loader import load_config
from taos.config.profile import (
    ProfileError,
    ProfileExistsError,
    default_taos_home,
    init_profile,
    profile_paths,
)
from taos.config.schema import TaosConfig
from taos.config.secrets import KNOWN_SECRETS, load_secrets
from taos.journal import db

runner = CliRunner()


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_taos_home_comes_from_env(taos_home: Path) -> None:
    assert profile.taos_home() == taos_home


def test_default_home_is_dot_taos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TAOS_HOME")

    assert default_taos_home() == Path.home() / ".taos"
    assert profile.taos_home() == Path.home() / ".taos"


def test_profile_paths_layout(taos_home: Path) -> None:
    paths = profile_paths("demo")

    assert paths.root == taos_home / "profiles" / "demo"
    assert paths.config == paths.root / "config.yaml"
    assert paths.env == paths.root / ".env"
    assert paths.trades_db == paths.root / "trades.db"
    assert paths.state_db == paths.root / "state.db"
    assert paths.logs == paths.root / "logs"


@pytest.mark.parametrize(
    "name", ["", "../etc", "a/b", "Demo", ".hidden", "x" * 65, "a b", "demo\n"]
)
def test_invalid_profile_names_are_rejected(name: str) -> None:
    with pytest.raises(ProfileError, match="profile name"):
        profile_paths(name)


def test_init_creates_complete_profile(taos_home: Path) -> None:
    paths = init_profile("demo").paths

    assert load_config(paths.config) == TaosConfig()
    assert _mode(paths.root) == 0o700
    assert _mode(paths.env) == 0o600
    assert paths.logs.is_dir()
    secrets = load_secrets(paths.env)
    assert secrets.available() == frozenset()
    env_keys = [line.split("=")[0] for line in paths.env.read_text().splitlines() if "=" in line]
    assert set(env_keys) == set(KNOWN_SECRETS)
    databases: tuple[tuple[Path, db.DatabaseKind], ...] = (
        (paths.trades_db, "trades"),
        (paths.state_db, "state"),
    )
    for path, kind in databases:
        conn = db.connect(path)
        assert db.migration_status(conn, kind).is_current
        conn.close()


def test_config_has_comment_for_every_field(taos_home: Path) -> None:
    text = init_profile("demo").paths.config.read_text(encoding="utf-8")

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        assert "#" in line, f"no comment: {line!r}"


def test_init_refuses_to_overwrite(taos_home: Path) -> None:
    paths = init_profile("demo").paths
    paths.config.write_text("equity_allocation: 999\n", encoding="utf-8")

    with pytest.raises(ProfileExistsError, match="--force"):
        init_profile("demo")
    assert "999" in paths.config.read_text(encoding="utf-8")


def test_force_backs_up_then_reinitialises(taos_home: Path) -> None:
    paths = init_profile("demo").paths
    paths.config.write_text("equity_allocation: 999\n", encoding="utf-8")

    result = init_profile("demo", force=True)

    assert load_config(paths.config) == TaosConfig()
    backups = list((taos_home / "backups" / "profiles").iterdir())
    assert backups == [result.backup]
    assert backups[0].name.startswith("demo-")
    assert "999" in (backups[0] / "config.yaml").read_text(encoding="utf-8")
    assert _mode(backups[0].parent) == 0o700


def test_two_forced_inits_keep_two_backups(taos_home: Path) -> None:
    init_profile("demo")
    init_profile("demo", force=True)
    init_profile("demo", force=True)

    assert len(list((taos_home / "backups" / "profiles").iterdir())) == 2


def test_cli_init(taos_home: Path) -> None:
    result = runner.invoke(app, ["init", "demo"])

    assert result.exit_code == 0, result.output
    assert (taos_home / "profiles" / "demo" / "config.yaml").exists()
    assert "demo" in result.output


def test_cli_init_refuses_existing_profile(taos_home: Path) -> None:
    runner.invoke(app, ["init", "demo"])

    result = runner.invoke(app, ["init", "demo"])

    assert result.exit_code == 1
    assert "--force" in result.output


def test_cli_init_force(taos_home: Path) -> None:
    runner.invoke(app, ["init", "demo"])

    result = runner.invoke(app, ["init", "demo", "--force"])

    assert result.exit_code == 0, result.output
    assert "backup" in result.output.lower()


def test_cli_init_rejects_bad_name(taos_home: Path) -> None:
    result = runner.invoke(app, ["init", "../x"])

    assert result.exit_code == 1
    assert not any(taos_home.rglob("config.yaml"))


def test_init_never_touches_real_home(taos_home: Path) -> None:
    assert Path(os.environ["TAOS_HOME"]) == taos_home
    assert Path.home() / ".taos" != taos_home


def test_failed_init_leaves_no_partial_profile(
    taos_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(db, "open_database", explode)

    with pytest.raises(RuntimeError, match="disk full"):
        init_profile("demo")

    assert list((taos_home / "profiles").iterdir()) == []


def test_failed_forced_init_keeps_existing_profile(
    taos_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = init_profile("demo").paths
    paths.config.write_text("equity_allocation: 999\n", encoding="utf-8")

    def explode(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(db, "open_database", explode)

    with pytest.raises(RuntimeError):
        init_profile("demo", force=True)

    assert "999" in paths.config.read_text(encoding="utf-8")
    assert not (taos_home / "backups").exists()


def test_new_taos_home_is_private(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "fresh" / "taos"
    monkeypatch.setenv("TAOS_HOME", str(home))

    init_profile("demo")

    assert _mode(home) == 0o700
    assert _mode(home / "profiles") == 0o700


def test_failed_swap_restores_previous_profile(
    taos_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = init_profile("demo").paths
    paths.config.write_text("equity_allocation: 999\n", encoding="utf-8")
    original_rename = Path.rename

    def flaky_rename(self: Path, target: Path) -> Path:
        if self.name.startswith(".demo.init-"):
            raise OSError("rename failed")
        return original_rename(self, target)

    monkeypatch.setattr(Path, "rename", flaky_rename)

    with pytest.raises(OSError, match="rename failed"):
        init_profile("demo", force=True)

    assert "999" in paths.config.read_text(encoding="utf-8")
    assert list((taos_home / "profiles").iterdir()) == [paths.root]


def _shared_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: int) -> Path:
    """TAOS_HOME yang sudah disiapkan sebelumnya (mis. provisi Pi: 0750 bergrup taos-ui)."""
    home = tmp_path / "shared"
    (home / "profiles").mkdir(parents=True)
    home.chmod(mode)
    (home / "profiles").chmod(mode)
    monkeypatch.setenv("TAOS_HOME", str(home))
    return home


def test_init_keeps_mode_of_a_provisioned_shared_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bug Pi: `taos init` mengencangkan /var/lib/taos(/profiles) 0750 -> 0700; dashboard 503."""
    home = _shared_home(tmp_path, monkeypatch, 0o750)

    init_profile("demo")

    assert _mode(home) == 0o750
    assert _mode(home / "profiles") == 0o750
    assert _mode(home / "profiles" / "demo") == 0o700  # folder BARU tetap privat


@pytest.mark.parametrize("mode", [0o755, 0o751, 0o770, 0o777, 0o550, 0o500])
def test_init_still_fixes_world_group_writable_or_unusable_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: int
) -> None:
    home = _shared_home(tmp_path, monkeypatch, mode)

    init_profile("demo")

    assert _mode(home) == 0o700
    assert _mode(home / "profiles") == 0o700


def test_init_refuses_home_owned_by_another_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _shared_home(tmp_path, monkeypatch, 0o750)
    stranger = os.geteuid() + 1
    monkeypatch.setattr(profile, "_current_uid", lambda: stranger)

    with pytest.raises(ProfileError, match="owned by"):
        init_profile("demo")
    assert _mode(home) == 0o750
    assert not (home / "profiles" / "demo").exists()
