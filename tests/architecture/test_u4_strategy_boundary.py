"""U4b (B62): batas editor strategi.

- Dashboard tidak pernah memanggil penulis strategi (hanya daemon lewat `ui.action`).
- Agent/LLM tetap tidak bisa mengaktifkan apa pun: tidak ada modul agent/tool/LLM yang mencapai
  aktivasi, pin tinjauan, atau penulis berkas editor; toolset `skill` hanya draft.
"""

import ast
from pathlib import Path

import pytest
from pydantic import ValidationError

from taos.config.schema import TaosConfig
from taos.tools.builtin.skill_tools import register_skill_tools
from taos.tools.registry import ToolRegistry
from taos.webactions.chat import web_toolsets

WRITERS = frozenset({
    "write_atomic", "make_folder", "record_review", "activate", "with_status", "write_draft",
    "set_fields",
})  # fmt: skip
WRITER_MODULES = frozenset({
    "taos.webactions.strategy_edit", "taos.webactions.strategy_status", "taos.skills.activation",
    "taos.skills.strategy_file", "taos.webactions.wiring",
})  # fmt: skip
AGENT_PACKAGES = ("tools", "agents", "llm", "core", "gateway", "pipeline", "memory", "context")


def _calls(source: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            func = node.func
            names.add(func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", ""))
    return names


def _imports(source: str) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


def test_dashboard_never_calls_a_strategy_writer(repo_root: Path) -> None:
    package = repo_root / "src" / "taos" / "dashboard"
    found = [
        f"{path.name}: {name}"
        for path in sorted(package.rglob("*.py"))
        for name in sorted(_calls(path.read_text(encoding="utf-8")) & WRITERS)
    ]

    assert found == []


def test_agent_code_cannot_reach_activation_or_the_editor(repo_root: Path) -> None:
    found: list[str] = []
    for package in AGENT_PACKAGES:
        for path in sorted((repo_root / "src" / "taos" / package).rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            found.extend(f"{package}/{path.name}: {m}" for m in _imports(source) & WRITER_MODULES)
            calls = _calls(source) & (WRITERS - {"write_draft"})
            found.extend(f"{package}/{path.name}: {c}()" for c in sorted(calls))

    assert found == []


def test_skill_toolset_only_lists_views_and_drafts(tmp_path: Path) -> None:
    registry = ToolRegistry()
    register_skill_tools(registry, tmp_path)

    names = {spec.name for spec in registry.view(("skill",)).specs()}
    assert names == {"skill_list", "skill_view", "skill_draft"}


def test_web_chat_never_gets_the_skill_toolset() -> None:
    with pytest.raises(ValidationError, match="skill"):
        TaosConfig.model_validate({"dashboard": {"chat_toolsets": ["market", "skill"]}})
    config = TaosConfig.model_validate({
        "gateway": {"telegram": {"toolsets": ["market", "skill", "trade"]}},
        "dashboard": {"chat_toolsets": ["market", "trade"], "chat_allow_trade": True},
    })  # fmt: skip

    assert "skill" not in web_toolsets(config)
