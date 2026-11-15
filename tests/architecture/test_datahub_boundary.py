"""Data Hub: modul pembaca (dipakai dashboard/RPC) tidak punya jalur jaringan atau penulisan.

Dashboard tidak punya internet dan tidak boleh menulis; modul yang ia impor harus bisa dibuktikan
bersih secara statis: tanpa httpx/socket/urllib/requests/subprocess dan tanpa memanggil fetcher.
"""

import ast
from pathlib import Path

import pytest

READERS = ("coverage", "store", "names", "rows", "errors")
NETWORK = ("httpx", "socket", "urllib", "requests", "http", "ssl", "subprocess", "websockets")
SYNC_SIDE = ("sync", "fetch", "runner", "job", "restfill", "archive")


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


def violations(path: Path) -> list[str]:
    bad: list[str] = []
    for module in sorted(_imports(path)):
        root = module.split(".")[0]
        if root in NETWORK:
            bad.append(f"{path.name}: {module}")
        if module.startswith("taos.datahub.") and module.split(".")[2] in SYNC_SIDE:
            bad.append(f"{path.name}: {module}")
    return bad


@pytest.mark.parametrize("name", READERS)
def test_reader_modules_have_no_network_or_sync_imports(repo_root: Path, name: str) -> None:
    assert violations(repo_root / "src" / "taos" / "datahub" / f"{name}.py") == []


def test_detector_sees_network_and_sync_imports(tmp_path: Path) -> None:
    sample = tmp_path / "x.py"
    sample.write_text("import httpx\nfrom taos.datahub.fetch import ArchiveClient\n")
    assert violations(sample) == ["x.py: httpx", "x.py: taos.datahub.fetch"]


def test_dashboard_data_api_uses_only_reader_modules(repo_root: Path) -> None:
    source = repo_root / "src" / "taos" / "dashboard" / "api_data.py"
    datahub = {m for m in _imports(source) if m.startswith("taos.datahub")}
    assert datahub == {
        "taos.datahub.coverage",
        "taos.datahub.errors",
        "taos.datahub.names",
        "taos.datahub.store",
        "taos.datahub.targets",
    }
    assert violations(repo_root / "src" / "taos" / "datahub" / "targets.py") == []
