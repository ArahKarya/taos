"""U3 (B60): unit systemd dashboard dan skrip provisi user `taos-dash`."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from taos.config.profile import ProfilePaths, profile_paths
from taos.config.share import SHARED_FILES, SHARED_TREES
from taos.rpc.server import socket_path, ui_socket_path


@pytest.fixture
def unit(repo_root: Path) -> str:
    return (repo_root / "deploy" / "taos-dashboard@.service").read_text(encoding="utf-8")


@pytest.fixture
def script(repo_root: Path) -> str:
    return (repo_root / "deploy" / "provision-dashboard-user.sh").read_text(encoding="utf-8")


def _directives(unit: str) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for line in unit.splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            found.setdefault(key, []).append(value)
    return found


def test_dashboard_runs_as_separate_user_without_write_access(unit: str) -> None:
    found = _directives(unit)

    assert found["User"] == ["taos-dash"]
    assert found["SupplementaryGroups"] == ["taos-ui"]
    assert found["ReadOnlyPaths"] == ["/var/lib/taos"]
    assert "ReadWritePaths" not in found
    assert found["IPAddressDeny"] == ["any"]
    assert found["IPAddressAllow"] == ["127.0.0.0/8 ::1 100.64.0.0/10"]
    assert found["NoNewPrivileges"] == ["yes"]


def test_script_is_strict_and_valid_bash(script: str, repo_root: Path) -> None:
    assert "set -euo pipefail" in script
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash not available")
    path = repo_root / "deploy" / "provision-dashboard-user.sh"
    subprocess.run([bash, "-n", str(path)], check=True)  # noqa: S603 - path dari repo


def test_script_never_reads_env_contents(script: str) -> None:
    code = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))
    for pattern in (r"cat\b", r"source\b", r"\.\s+\S*\.env", r"<\s*\S*\.env", r"sed\b", r"cp\b"):
        assert not re.search(pattern, code), pattern
    # .env hanya pernah dikencangkan (0600 lewat pembantu fd-aman), tidak pernah dibuka.
    assert "--mode 0600 file" in code


def test_script_shares_the_same_files_as_the_daemon(script: str, repo_root: Path) -> None:
    files = re.search(r"SHARED_FILES=\(([^)]*)\)", script)
    trees = re.search(r"SHARED_TREES=\(([^)]*)\)", script)
    assert files is not None
    assert trees is not None

    assert tuple(files.group(1).split()) == SHARED_FILES
    assert tuple(trees.group(1).split()) == SHARED_TREES
    helper = (repo_root / "deploy" / "share_tree.py").read_text(encoding="utf-8")
    assert "DIR_MODE = 0o2750" in helper
    assert "FILE_MODE = 0o640" in helper
    assert "0o660" not in helper  # tidak ada berkas yang boleh ditulis grup


PLACEHOLDER = "unitprofile"


def _profile_template(unit: str, monkeypatch: pytest.MonkeyPatch) -> tuple[str, ProfilePaths]:
    """Path profil menurut KODE (`profile_paths`) di bawah TAOS_HOME unit, dengan `%i`."""
    home = _directives(unit)["Environment"]
    taos_home = next(v.split("=", 1)[1] for v in home if v.startswith("TAOS_HOME="))
    monkeypatch.setenv("TAOS_HOME", taos_home)
    return taos_home, profile_paths(PLACEHOLDER)


def _templated(path: Path) -> str:
    return str(path).replace(f"/{PLACEHOLDER}", "/%i")


def test_unit_paths_are_derived_from_profile_paths(
    unit: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M1: InaccessiblePaths dulu menunjuk `/var/lib/taos/%i/...` padahal profil ada di
    `$TAOS_HOME/profiles/<nama>`: lapis kedua itu tidak melindungi apa pun."""
    taos_home, paths = _profile_template(unit, monkeypatch)
    found = _directives(unit)
    hidden = set(found["InaccessiblePaths"][0].split())

    expected = {f"-{_templated(p)}" for p in (paths.env, socket_path(paths), paths.market_db)}
    assert hidden == expected
    assert found["ReadOnlyPaths"] == [taos_home]
    assert all(h.removeprefix("-").startswith(taos_home + "/") for h in hidden)
    # Socket UI dan journal tetap terlihat (tidak tersembunyi) di bawah ReadOnlyPaths.
    for visible in (ui_socket_path(paths), paths.trades_db, paths.state_db, paths.logs):
        assert f"-{_templated(visible)}" not in hidden
        assert str(visible).startswith(taos_home + "/")
    assert found["ExecStart"] == ["/opt/taos/.venv/bin/taos dashboard --profile %i"]


def test_sabotage_old_unit_paths_are_detected(unit: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _home, paths = _profile_template(unit, monkeypatch)
    old = "-/var/lib/taos/%i/.env"

    assert old != f"-{_templated(paths.env)}"
