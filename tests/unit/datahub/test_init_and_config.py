"""`taos init` menyiapkan pohon hub; config `datahub:` tidak bisa diubah agent maupun web."""

import stat
from pathlib import Path

import pytest

from taos.config.profile import init_profile
from taos.datahub.names import hub_root
from taos.settings.fields import CLI_ONLY


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("TAOS_HOME", str(tmp_path))
    return tmp_path


def test_init_creates_a_private_hub_tree(home: Path) -> None:
    init_profile("demo")
    root = hub_root(home)
    assert root.is_dir()
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert stat.S_IMODE(root.parent.stat().st_mode) == 0o700


def test_init_leaves_a_provisioned_hub_tree_alone(home: Path) -> None:
    root = hub_root(home)
    root.mkdir(parents=True)
    root.parent.chmod(0o750)
    root.chmod(0o750)
    init_profile("demo")
    assert stat.S_IMODE(root.stat().st_mode) == 0o750
    assert stat.S_IMODE(root.parent.stat().st_mode) == 0o750


def test_datahub_settings_are_cli_only() -> None:
    """Tidak ada layar web/tool agent yang menulis `datahub:` (CLI_ONLY = hanya config.yaml)."""
    assert "datahub" in CLI_ONLY
