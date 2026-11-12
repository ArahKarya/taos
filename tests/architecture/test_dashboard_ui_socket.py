"""U3 (B60): paket dashboard hanya mencapai socket UI `rpc-ui.sock`, tidak pernah `rpc.sock`."""

import ast
import re
from pathlib import Path

# Nama yang menunjuk ke socket penuh daemon atau ke klien yang memakainya.
FULL_SOCKET = re.compile(r"rpc\.sock|\bSOCKET_FILE\b|(?<!ui_)\bsocket_path\b|\bprobe\b")


def _sources(repo_root: Path) -> dict[str, str]:
    package = repo_root / "src" / "taos" / "dashboard"
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(package.rglob("*.py"))}


def test_dashboard_never_names_the_full_socket(repo_root: Path) -> None:
    found = [
        f"{name}: {match.group(0)}"
        for name, source in _sources(repo_root).items()
        for match in FULL_SOCKET.finditer(source)
    ]

    assert found == []


def test_detector_sees_full_socket_references() -> None:
    assert FULL_SOCKET.search("from taos.rpc.server import socket_path")
    assert FULL_SOCKET.search("root / 'rpc.sock'")
    assert not FULL_SOCKET.search("ui_socket_path(paths)")
    assert not FULL_SOCKET.search("UI_SOCKET_FILE")


def test_only_daemon_module_imports_rpc_and_only_the_ui_path(repo_root: Path) -> None:
    imports: dict[str, set[str]] = {}
    for name, source in _sources(repo_root).items():
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("taos.rpc"):
                imports.setdefault(name, set()).update(
                    f"{node.module}.{alias.name}" for alias in node.names
                )

    assert set(imports) == {"daemon.py"}
    assert imports["daemon.py"] == {
        "taos.rpc.client.DaemonUnavailableError", "taos.rpc.client.NoDaemonError",
        "taos.rpc.client.RemoteError", "taos.rpc.client.call",
        "taos.rpc.server.ui_socket_path",
    }  # fmt: skip
