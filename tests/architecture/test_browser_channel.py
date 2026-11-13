"""B65 §5: kanal browser hanya-baca dan terisolasi dari jalur pasar.

- Modul browser tidak mengimpor `risk/`, `oms/`, `venues/` (juga LLM, tool, penulis setelan).
- Tidak ada port debug TCP, tidak ada shell, dan tidak ada aksi input/form/cookie di CDP.
- Satu-satunya JavaScript yang dievaluasi adalah konstanta modul `snapshot`.
"""

import ast
from pathlib import Path

import pytest

from tests.architecture.test_layering import violations

BROWSER_FILES = ("src/taos/research/browser", "src/taos/research/channels/browser.py")
FORBIDDEN = ("taos.risk", "taos.oms", "taos.venues", "taos.llm", "taos.tools", "taos.settings")
# Domain/metode CDP yang bisa menulis, mengetik, atau membaca kredensial.
WRITE_LIKE = (
    "Input.", "Network.setCookie", "Network.getCookies", "Network.getAllCookies",
    "Storage.", "DOM.setFileInputFiles", "Page.setDownloadBehavior\", {\"behavior\": \"allow",
    "remote-debugging-port", "shell=True", "Runtime.callFunctionOn", "DOM.focus",
)  # fmt: skip


def _sources(repo_root: Path) -> dict[Path, str]:
    files: list[Path] = []
    for entry in BROWSER_FILES:
        path = repo_root / entry
        files.extend(sorted(path.rglob("*.py")) if path.is_dir() else [path])
    return {path: path.read_text(encoding="utf-8") for path in files}


@pytest.mark.parametrize("forbidden", FORBIDDEN)
def test_browser_modules_do_not_reach_the_market(forbidden: str, repo_root: Path) -> None:
    assert violations(repo_root / "src/taos/research/browser", forbidden) == []
    channel = repo_root / "src/taos/research/channels"
    assert [v for v in violations(channel, forbidden) if v.startswith("browser.py")] == []


def test_no_write_like_cdp_calls_or_tcp_debug_port(repo_root: Path) -> None:
    offenders = [
        f"{path.name}: {needle}"
        for path, text in _sources(repo_root).items()
        for needle in WRITE_LIKE
        if needle in text
    ]

    assert offenders == []


def test_runtime_evaluate_only_receives_module_constants(repo_root: Path) -> None:
    # `Runtime.evaluate` hanya dipanggil di driver, dengan skrip dari `snapshot` (konstanta).
    driver = (repo_root / "src/taos/research/browser/driver.py").read_text(encoding="utf-8")
    calls = [
        node
        for node in ast.walk(ast.parse(driver))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_evaluate"
    ]
    scripts = {ast.unparse(call.args[0]) for call in calls}

    assert scripts <= {"SNAPSHOT_SCRIPT", "SCROLL_SCRIPTS['up' if direction == 'up' else 'down']"}
    assert driver.count('"Runtime.evaluate"') == 1
