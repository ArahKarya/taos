"""Modul finansial tidak boleh memakai `float`.

Yang dilarang: literal float, panggilan `float(...)`, dan `float` di anotasi tipe.
`isinstance(x, float)` tetap boleh karena dipakai untuk *menolak* float.
"""

import ast
from pathlib import Path

import pytest

# Diperluas ke risk/ dan oms/ saat modul itu dibuat (F2-F3).
FINANCE_MODULES = (
    "src/taos/journal/decimal_codec.py",
    "src/taos/config/schema.py",
    "src/taos/config/validate.py",
    "src/taos/config/validate_cex.py",
    "src/taos/marketdata/exchanges.py",
    "src/taos/domain/money_format.py",
    "src/taos/domain/types.py",
    "src/taos/domain/rounding.py",
    "src/taos/venues/base.py",
    "src/taos/venues/paper.py",
    "src/taos/risk/snapshot.py",
    "src/taos/risk/checks.py",
    "src/taos/risk/engine.py",
    "src/taos/risk/killswitch.py",
    "src/taos/risk/breakers.py",
    "src/taos/oms/ids.py",
    "src/taos/oms/journal.py",
    "src/taos/oms/oms.py",
    "src/taos/oms/positions.py",
    "src/taos/oms/reconcile.py",
    "src/taos/oms/snapshot_builder.py",
    "src/taos/oms/guardian.py",
    "src/taos/oms/panic.py",
    "src/taos/operator.py",
    "src/taos/dashboard/fmt.py",
    "src/taos/dashboard/queries.py",
    "src/taos/dashboard/render.py",
    "src/taos/dashboard/apijson.py",
    "src/taos/dashboard/api_journal.py",
    "src/taos/dashboard/api_trades.py",
    "src/taos/dashboard/api_overview.py",
    "src/taos/dashboard/api_alerts.py",
    "src/taos/dashboard/api_series.py",
    "src/taos/dashboard/api_candles.py",
    "src/taos/rpc/reads.py",
    "src/taos/runtime.py",
    "src/taos/eval/metrics.py",
    "src/taos/backtest/market.py",
    "src/taos/backtest/engine.py",
    "src/taos/backtest/trades.py",
    "src/taos/backtest/results.py",
    "src/taos/skills/library.py",
    "src/taos/eval/journal.py",
    "src/taos/oms/costs.py",
    "src/taos/oms/pnl.py",
    "src/taos/report.py",
    "src/taos/promote_eval.py",
    "src/taos/eval/significance.py",  # Q1 (review L6)
    "src/taos/eval/trials.py",
    "src/taos/backtest/edge.py",
    "src/taos/browse/query.py",
    "src/taos/browse/export.py",
    "src/taos/cost_tracking.py",
    "src/taos/venues/binance.py",
    "src/taos/venues/binance_setup.py",
    "src/taos/venues/hyperliquid.py",
    "src/taos/venues/hyperliquid_codec.py",
    "src/taos/config/signer_schema.py",
    "src/taos/signer/policy.py",
    "src/taos/signer/rules.py",
    "src/taos/signer/ledger.py",
    "src/taos/signer/protocol.py",
    "src/taos/signer/service.py",
    "src/taos/venues/solana_codec.py",
    "src/taos/venues/solana_rpc.py",
    "src/taos/venues/solana_fills.py",
    "src/taos/venues/solana_confirm.py",
    "src/taos/marketdata/stream_codecs.py",
    "src/taos/eval/live_significance.py",
    "src/taos/eval/live_prices.py",
    "src/taos/dashboard/api_significance.py",
    "src/taos/datahub/rows.py",  # Data Hub: harga/volume eksak, waktu integer
    "src/taos/datahub/archive.py",
    "src/taos/datahub/store.py",
    "src/taos/datahub/restfill.py",
    "src/taos/datahub/history.py",
    "src/taos/datahub/coverage.py",
    "src/taos/datahub/names.py",
)


def _mentions_float(node: ast.AST | None) -> bool:
    if node is None:
        return False
    return any(isinstance(n, ast.Name) and n.id == "float" for n in ast.walk(node))


def _annotations(tree: ast.AST) -> list[ast.AST | None]:
    found: list[ast.AST | None] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
            args += [a for a in (node.args.vararg, node.args.kwarg) if a is not None]
            found += [a.annotation for a in args]
            found.append(node.returns)
        elif isinstance(node, ast.AnnAssign):
            found.append(node.annotation)
    return found


def float_violations(source: str) -> list[str]:
    tree = ast.parse(source)
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, float):
            violations.append(f"line {node.lineno}: float literal {node.value!r}")
        elif isinstance(node, ast.Call) and _mentions_float(node.func):
            violations.append(f"line {node.lineno}: float() call")
    violations += [
        f"line {getattr(a, 'lineno', '?')}: float in annotation"
        for a in _annotations(tree)
        if _mentions_float(a)
    ]
    return violations


@pytest.mark.parametrize(
    "source",
    [
        "x = 0.1",
        "y = float('1.5')",
        "def f(a: float) -> None: ...",
        "def f(a: int) -> float: ...",
        "price: float | None = None",
        "def f(*a: float) -> None: ...",
    ],
)
def test_detector_catches_float(source: str) -> None:
    assert float_violations(source) != []


def test_detector_allows_rejecting_float() -> None:
    source = "def f(v: object) -> None:\n    if isinstance(v, float):\n        raise TypeError\n"

    assert float_violations(source) == []


@pytest.mark.parametrize("module", FINANCE_MODULES)
def test_finance_module_has_no_float(module: str, repo_root: Path) -> None:
    path = repo_root / module

    assert float_violations(path.read_text(encoding="utf-8")) == []
