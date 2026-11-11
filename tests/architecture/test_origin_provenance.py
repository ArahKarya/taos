"""Agent tidak bisa memilih `origin` sebuah order (FR-SEC-07).

`origin` `operator`/`guardian` melewati R4/R7/R13 (FR-RISK-07), jadi hanya kode tepercaya yang
boleh menghasilkannya:

1. Tidak ada skema tool yang memuat properti `origin` (statis: tidak ada kunci dict `"origin"`
   di modul tool; dinamis: skema toolset trading yang terdaftar).
2. Toolset trade memaksa `origin="agent"` secara eksplisit di setiap pembuatan intent dan
   penutupan; handler tool tidak punya parameter `origin`.
3. Literal `origin="operator"`/`"guardian"` hanya muncul di modul OMS/operator/guardian (dan dua
   simulasi yang tidak pernah mencapai venue nyata, lihat `TRUSTED_SITES`).
4. `origin=<ekspresi>` (bukan literal) hanya di lapisan penerus OMS, sehingga tidak ada jalur
   yang meneruskan nilai dari luar (argumen tool, teks model) ke `origin`.
"""

import ast
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import cast

import pytest

from taos.oms.oms import Oms
from taos.tools.builtin.trading import register_trading_tools
from taos.tools.builtin.trading_context import MarketReader, TradingContext
from taos.tools.registry import ToolRegistry

SRC = Path(__file__).resolve().parents[2] / "src" / "taos"
TRUSTED = frozenset({"operator", "guardian"})
TRUSTED_SITES = frozenset(
    {
        "oms/guardian.py",  # stop guardian (FR-OMS-06)
        "oms/panic.py",  # penegakan /panic dari operator
        "oms/oms.py",  # penutupan darurat stop gagal = guardian (PRD 8.3)
        "operator.py",  # perintah operator CLI/gateway
        "cli.py",
        # Simulasi, tidak pernah mencapai venue nyata: intent hanya untuk validasi aturan pasar
        # paper, dan penutupan akhir jendela backtest.
        "venues/paper.py",
        "backtest/engine.py",
    }
)
# Lapisan yang meneruskan parameter `origin: Origin` milik pemanggil OMS.
FORWARDING_SITES = frozenset({"oms/oms.py", "oms/closing.py"})
# Paket yang dijalankan atas nama agent/model; hanya boleh menulis `origin="agent"`.
AGENT_PACKAGES = ("tools", "skills", "core", "agents", "llm", "pipeline", "prompt", "context")
TRADE_TOOLS = "tools/builtin/trade.py"
# Panggilan yang menghasilkan intent atau order (OrderRecord dari DB hanya dibaca, bukan dibuat).
ORIGIN_CALLS = frozenset({"OrderIntent", "close_position", "reduce_position"})
INTENT_CALLS = ORIGIN_CALLS | {"replace"}  # dataclasses.replace(intent, origin=...)


def _origin_keywords(tree: ast.AST) -> Iterator[tuple[ast.Call, ast.keyword]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node) in INTENT_CALLS:
            for keyword in node.keywords:
                if keyword.arg == "origin":
                    yield node, keyword


def _call_name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else ""


def _literal(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _sources() -> Iterator[tuple[str, ast.AST]]:
    for path in sorted(SRC.rglob("*.py")):
        yield path.relative_to(SRC).as_posix(), ast.parse(path.read_text(encoding="utf-8"))


def origin_sites(sources: Iterator[tuple[str, ast.AST]]) -> dict[str, set[str]]:
    """Klasifikasi per berkas: `trusted`, `agent`, `expression`, `unpacked` (OrderIntent(**x))."""
    sites: dict[str, set[str]] = {}
    for rel, tree in sources:
        for _call, keyword in _origin_keywords(tree):
            value = _literal(keyword.value)
            kind = "expression" if value is None else ("trusted" if value in TRUSTED else value)
            sites.setdefault(kind, set()).add(rel)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and _call_name(node) == "OrderIntent"
                and any(k.arg is None for k in node.keywords)
            ):
                sites.setdefault("unpacked", set()).add(rel)
    return sites


def schema_keys(tree: ast.AST) -> set[str]:
    return {
        key.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Dict)
        for key in node.keys
        if isinstance(key, ast.Constant) and isinstance(key.value, str)
    }


# --- detektor --------------------------------------------------------------------------------


def test_detector_classifies_origin_sites() -> None:
    source = (
        "OrderIntent(origin='guardian')\nclose_position(origin='agent')\n"
        "reduce_position(origin=x)\nOrderIntent(**kwargs)\nOrderRecord(origin=row)\n"
    )
    sites = origin_sites(iter([("m.py", ast.parse(source))]))

    assert sites == {
        "trusted": {"m.py"},
        "agent": {"m.py"},
        "expression": {"m.py"},
        "unpacked": {"m.py"},
    }
    assert "origin" in schema_keys(ast.parse("{'properties': {'origin': {}}}"))


# --- aturan ---------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def sites() -> dict[str, set[str]]:
    return origin_sites(_sources())


def test_trusted_origins_only_come_from_oms_operator_and_guardian(
    sites: dict[str, set[str]],
) -> None:
    assert sites.get("trusted", set()) <= TRUSTED_SITES
    assert {"oms/guardian.py", "oms/panic.py"} <= sites.get("trusted", set())  # detektor hidup


def test_origin_is_never_computed_outside_the_oms_forwarding_layer(
    sites: dict[str, set[str]],
) -> None:
    assert sites.get("expression", set()) <= FORWARDING_SITES
    assert sites.get("unpacked", set()) == set()
    unknown = set(sites) - {"trusted", "agent", "expression", "unpacked"}
    assert unknown == set(), f"unexpected origin literal(s): {unknown}"


def test_agent_packages_only_ever_write_origin_agent(sites: dict[str, set[str]]) -> None:
    agent_side = {
        rel
        for kind in ("trusted", "expression", "unpacked")
        for rel in sites.get(kind, set())
        if rel.split("/", 1)[0] in AGENT_PACKAGES
    }

    assert agent_side == set()


def test_trade_tools_force_origin_agent_explicitly() -> None:
    tree = ast.parse((SRC / TRADE_TOOLS).read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _call_name(node) in ORIGIN_CALLS
    ]
    origins = [
        next((_literal(k.value) for k in call.keywords if k.arg == "origin"), None)
        for call in calls
    ]

    # Tidak bergantung pada default dataclass: setiap panggilan menulis "agent" sendiri.
    assert len(calls) >= 3
    assert origins == ["agent"] * len(calls)


def test_trade_tool_handlers_take_no_origin_parameter() -> None:
    tree = ast.parse((SRC / TRADE_TOOLS).read_text(encoding="utf-8"))
    params = {
        arg.arg
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        for arg in (*node.args.args, *node.args.kwonlyargs)
    }

    assert "origin" not in params


def test_no_tool_module_declares_an_origin_schema_key() -> None:
    offenders = sorted(
        rel
        for rel, tree in _sources()
        if rel.startswith(("tools/", "skills/")) and "origin" in schema_keys(tree)
    )

    assert offenders == []


def _properties(schema: Mapping[str, object]) -> Iterator[str]:
    """Semua nama properti, termasuk yang bersarang."""
    for key, value in schema.items():
        if key == "properties" and isinstance(value, Mapping):
            yield from cast("Mapping[str, object]", value)
        if isinstance(value, Mapping):
            yield from _properties(cast("Mapping[str, object]", value))


def test_registered_trading_tool_schemas_reject_origin() -> None:
    registry = ToolRegistry()
    ctx = TradingContext(
        oms=cast("Oms", object()),  # registrasi tidak menyentuh OMS
        market=cast("MarketReader", object()),
        venue="paper",
        symbols=("BTC/USDT",),
    )
    register_trading_tools(registry, ctx)
    specs = registry.view(registry.toolsets()).specs()

    assert {"propose_order", "close_position"} <= {s.name for s in specs}
    for spec in specs:
        assert "origin" not in set(_properties(spec.parameters)), spec.name
        if spec.name in {"propose_order", "close_position", "cancel_order", "move_stop"}:
            # Argumen tak dikenal (mis. origin) ditolak validator sebelum handler berjalan.
            assert spec.parameters.get("additionalProperties") is False, spec.name
