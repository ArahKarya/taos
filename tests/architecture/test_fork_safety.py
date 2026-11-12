"""U3 review M5: daemon multithread tidak menjalankan kode Python di antara fork dan exec."""

import ast
from pathlib import Path

from taos.webactions.backtests import limited_argv
from taos.webactions.child_limits import main


def _preexec_calls(source: str) -> list[int]:
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and any(k.arg == "preexec_fn" for k in node.keywords)
    ]


def test_no_preexec_fn_anywhere_in_taos(repo_root: Path) -> None:
    found = [
        f"{path.relative_to(repo_root)}:{line}"
        for path in sorted((repo_root / "src" / "taos").rglob("*.py"))
        for line in _preexec_calls(path.read_text(encoding="utf-8"))
    ]

    assert found == []


def test_detector_sees_preexec_fn() -> None:
    assert _preexec_calls("subprocess.Popen(['x'], preexec_fn=f)") == [1]


def test_limits_are_applied_by_a_fresh_interpreter() -> None:
    argv = limited_argv(["/bin/true"])

    assert argv[1:3] == ["-m", "taos.webactions.child_limits"]
    assert argv[-2:] == ["--", "/bin/true"]


def test_wrapper_refuses_bad_usage() -> None:
    assert main(["900", "x", "10", "--", "/bin/true"]) == 2
    assert main(["900", "1", "10", "/bin/true"]) == 2
