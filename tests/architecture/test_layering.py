"""Aturan lapisan impor.

- `risk/` tidak boleh mengimpor `llm/` (CLAUDE.md aturan 6), `core/`, `tools/`, atau `skills/`
  (docs/specs/F2-trading-paper.md).
- `core/` dan `tools/` hanya memakai `taos.llm.types`, tidak pernah transport konkret
  (docs/specs/F1-agent-core.md).
- `backtest/` tidak menyentuh LLM; `eval/` murni (tanpa OMS, venue, atau LLM).
"""

import ast
from pathlib import Path

import pytest

# (paket yang diperiksa, prefiks impor terlarang)
RULES = (
    ("taos.risk", "taos.llm"),
    ("taos.risk", "taos.core"),
    ("taos.risk", "taos.tools"),
    ("taos.risk", "taos.skills"),
    ("taos.core", "taos.llm.transports"),
    ("taos.tools", "taos.llm.transports"),
    # Satu jalur ke pasar (CLAUDE.md aturan 2): hanya oms/ yang berbicara dengan venue.
    ("taos.tools", "taos.venues"),
    ("taos.core", "taos.venues"),
    ("taos.skills", "taos.venues"),
    ("taos.risk", "taos.oms"),
    # Backtest hanya menjalankan bagian script (FR-SKL-06); metrik adalah fungsi murni.
    ("taos.backtest", "taos.llm"),
    ("taos.eval", "taos.llm"),
    ("taos.eval", "taos.oms"),
    ("taos.eval", "taos.venues"),
    # Riset hanya baca (#24, docs/06 R18): tidak menyentuh pasar, risk, LLM, atau tool trading.
    ("taos.research", "taos.oms"),
    ("taos.research", "taos.venues"),
    ("taos.research", "taos.risk"),
    ("taos.research", "taos.llm"),
    ("taos.research", "taos.tools"),
    # Signer (F7-2, FR-SEC-04) berdiri sendiri: tidak memuat agent, LLM, OMS, venue, atau risk,
    # sehingga proses `taos signer` tidak pernah menjalankan kode jalur agent.
    ("taos.signer", "taos.llm"),
    ("taos.signer", "taos.core"),
    ("taos.signer", "taos.tools"),
    ("taos.signer", "taos.agents"),
    ("taos.signer", "taos.oms"),
    ("taos.signer", "taos.venues"),
    ("taos.signer", "taos.risk"),
    ("taos.signer", "taos.gateway"),
    ("taos.signer", "taos.runtime"),
    # Dashboard hanya-baca (#135, B46): tidak menyentuh pasar, LLM, tool, atau RPC daemon.
    # `taos journal` (FR-JRN-04) hanya membaca journal: tanpa pasar, LLM, tool, RPC, atau OMS.
    ("taos.browse", "taos.venues"),
    ("taos.browse", "taos.llm"),
    ("taos.browse", "taos.tools"),
    ("taos.browse", "taos.rpc"),
    ("taos.browse", "taos.oms"),
    ("taos.browse", "taos.risk"),
    ("taos.dashboard", "taos.venues"),
    ("taos.dashboard", "taos.llm"),
    ("taos.dashboard", "taos.tools"),
    ("taos.dashboard", "taos.rpc"),
    ("taos.dashboard", "taos.oms.oms"),
    ("taos.dashboard", "taos.operator"),
    # Review #138 M3: dashboard tidak pernah memuat .env (kunci API), hanya dashboard.token.
    ("taos.dashboard", "taos.config.secrets"),
    # Papan pipeline (F8, B49): hanya analisis/usulan; tidak ada jalur ke venue, risk, atau
    # tool trade/akun/memori/delegasi.
    ("taos.pipeline", "taos.venues"),
    ("taos.pipeline", "taos.risk"),
    ("taos.pipeline", "taos.oms.oms"),
    ("taos.pipeline", "taos.tools.builtin.trade"),
    ("taos.pipeline", "taos.tools.builtin.trading"),
    ("taos.pipeline", "taos.tools.builtin.account"),
    ("taos.pipeline", "taos.tools.builtin.memory_tools"),
    ("taos.pipeline", "taos.tools.builtin.delegate_tools"),
    ("taos.pipeline", "taos.tools.builtin.journal_tools"),
)


def imported_modules(source: str) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
            modules.update(f"{node.module}.{alias.name}" for alias in node.names)
    return modules


def violations(package_dir: Path, forbidden: str) -> list[str]:
    found: list[str] = []
    for path in sorted(package_dir.rglob("*.py")):
        for module in imported_modules(path.read_text(encoding="utf-8")):
            if module == forbidden or module.startswith(f"{forbidden}."):
                found.append(f"{path.name}: {module}")
    return found


def test_detector_finds_forbidden_imports() -> None:
    source = "from taos.llm.transports.anthropic_messages import X\nimport taos.llm\n"

    assert "taos.llm.transports.anthropic_messages" in imported_modules(source)
    assert "taos.llm" in imported_modules(source)


@pytest.mark.parametrize(("package", "forbidden"), RULES)
def test_layering(package: str, forbidden: str, repo_root: Path) -> None:
    package_dir = repo_root / "src" / Path(*package.split("."))
    if not package_dir.exists():
        pytest.skip(f"{package} belum dibuat")

    assert violations(package_dir, forbidden) == []
