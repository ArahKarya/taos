"""U3 (B60): unit systemd dashboard dan skrip provisi user `taos-dash`."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from taos.config.share import SHARED_FILES, SHARED_TREES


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
    hidden = found["InaccessiblePaths"][0]
    for name in (".env", "rpc.sock", "market.duckdb"):
        assert f"-/var/lib/taos/%i/{name}" in hidden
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
    # .env hanya pernah dikencangkan (go-rwx), tidak pernah dibuka.
    assert "chmod go-rwx" in code


def test_script_shares_the_same_files_as_the_daemon(script: str) -> None:
    files = re.search(r"SHARED_FILES=\(([^)]*)\)", script)
    trees = re.search(r"SHARED_TREES=\(([^)]*)\)", script)
    assert files is not None
    assert trees is not None

    assert tuple(files.group(1).split()) == SHARED_FILES
    assert tuple(trees.group(1).split()) == SHARED_TREES
    assert "chmod 2750" in script
    assert "chmod 0640" in script
    assert "chmod 0660" not in script  # tidak ada berkas yang boleh ditulis grup
