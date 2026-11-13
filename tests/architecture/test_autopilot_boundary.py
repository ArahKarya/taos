"""A1 §0 (B66): autopilot tidak punya jalan ke pasar, risk, config, riset, atau aksi darurat.

- Impor langsung paket `taos.autopilot`: tanpa `oms`, `venues`, `risk`, penulis config/setelan,
  promosi, riset, memori, aksi darurat web, atau perakitan web (yang memuat penulis setelan).
- Impor transitif (proses Python baru): memuat modul autopilot tidak memuat satu pun dari itu.
- Eksekutor hanya memanggil empat aksi strategi web (pause, save, activate, backtest) ditambah
  `daemon-restart` U4a (restart terkendali di akhir siklus agar aktivasi berlaku).
"""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

from tests.architecture.test_layering import imported_modules, violations

FORBIDDEN = (
    "taos.oms", "taos.venues", "taos.risk", "taos.settings.configwrite", "taos.settings.guard",
    "taos.settings.files", "taos.settings.envfile", "taos.webactions.settings",
    "taos.webactions.settings_ops", "taos.webactions.emergency", "taos.webactions.wiring",
    "taos.promotion", "taos.promote", "taos.research", "taos.memory", "taos.runtime",
    "taos.dashboard", "taos.tools",
)  # fmt: skip
ALLOWED_STEPS = frozenset(
    {"strategy-pause", "strategy-save", "strategy-activate", "backtest", "daemon-restart"}
)


@pytest.mark.parametrize("forbidden", FORBIDDEN)
def test_autopilot_package_imports(forbidden: str, repo_root: Path) -> None:
    package = repo_root / "src" / "taos" / "autopilot"

    assert violations(package, forbidden) == []


def test_detector_sees_a_planted_import() -> None:
    assert "taos.oms.oms" in imported_modules("from taos.oms.oms import Oms\n")


def test_autopilot_modules_do_not_load_forbidden_modules_transitively() -> None:
    code = (
        "import sys\n"
        "import taos.autopilot.cycle, taos.autopilot.cli, taos.autopilot.view\n"
        f"bad = [m for m in sys.modules if any(m == f or m.startswith(f + '.') for f in {FORBIDDEN!r})]\n"  # noqa: E501
        "print(','.join(sorted(bad)))\n"
    )
    found = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,  # noqa: S603
                           check=True, timeout=60)  # fmt: skip

    assert found.stdout.strip() == ""


def test_executor_only_calls_the_strategy_actions_and_the_restart(repo_root: Path) -> None:
    source = (repo_root / "src" / "taos" / "autopilot" / "executor.py").read_text("utf-8")
    steps: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "Step":
            first = node.args[0]
            assert isinstance(first, ast.Constant), "Step names must be literals"
            steps.add(str(first.value))

    assert steps == ALLOWED_STEPS


def test_dashboard_reads_autopilot_through_the_pure_view_only(repo_root: Path) -> None:
    source = (repo_root / "src" / "taos" / "dashboard" / "api_autopilot.py").read_text("utf-8")
    modules = {m for m in imported_modules(source) if m.startswith("taos.autopilot")}

    assert modules <= {"taos.autopilot.view", "taos.autopilot.view.autopilot_view"}
