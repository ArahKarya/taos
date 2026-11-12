"""U5: keluaran `taos profile promote` dikunci byte demi byte (refaktor evaluator murni, B63).

Golden ditulis dari CLI SEBELUM refaktor `promote.assess`; test ini harus tetap hijau sesudahnya.
"""

import json
import os
from functools import partial
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from taos.cli import app
from taos.config.profile import init_profile, profile_paths
from taos.journal import db
from taos.promote import promote

GOLDEN = Path(__file__).resolve().parents[1] / "fixtures" / "promote_cli_golden.json"
cli = CliRunner()
NOW = datetime(2026, 11, 20, 6, 30, tzinfo=UTC)
SHADOW = """# profil shadow untuk uji
mode: shadow  # mode sekarang
equity_allocation: 300
venues:
  binance:
    type: ccxt
    exchange: binance
    testnet: true
risk:
  allowlist:
    binance: [BTC/USDT]
"""
HL = """mode: {mode}
base_currency: USDC
equity_allocation: 300
venues:
  hl:
    type: ccxt
    exchange: hyperliquid
    market: perp
    testnet: true
risk:
  allowlist:
    hl: [BTC/USDC:USDC]
"""


def _shadow(name: str, days: int, *, mismatch: bool = False) -> None:
    paths = init_profile(name).paths
    paths.config.write_text(SHADOW, encoding="utf-8")
    conn = db.open_database(paths.trades_db, "trades")
    now = NOW
    conn.execute("INSERT INTO external_baselines (venue, recorded_at) VALUES ('binance', ?)",
                 ((now - timedelta(days=days, hours=1)).isoformat(),))  # fmt: skip
    status = "mismatch" if mismatch else "ok"
    conn.execute("INSERT INTO reconciliations (id, venue, status, at) VALUES ('r1', 'binance', ?,"
                 " ?)", (status, (now - timedelta(hours=1)).isoformat()))  # fmt: skip
    conn.close()


def _scenarios() -> dict[str, list[str]]:
    return {
        "paper": ["profile", "promote", "--profile", "pp", "--no-baselines"],
        "shadow_short": ["profile", "promote", "--profile", "sp", "--no-baselines"],
        "shadow_paper": ["profile", "promote", "--profile", "sp", "--paper", "pp",
                         "--no-baselines"],
        "shadow_yes_not_ready": ["profile", "promote", "--profile", "sp", "--yes",
                                 "--no-baselines"],
        "hl_shadow_yes": ["profile", "promote", "--profile", "hl", "--yes", "--no-baselines"],
        "hl_again": ["profile", "promote", "--profile", "hl", "--no-baselines"],
        "missing": ["profile", "promote", "--profile", "nope", "--no-baselines"],
    }  # fmt: skip


def _run_all() -> dict[str, dict[str, object]]:
    init_profile("pp")
    _shadow("sp", 3, mismatch=True)
    init_profile("hl").paths.config.write_text(HL.format(mode="shadow"), encoding="utf-8")
    found: dict[str, dict[str, object]] = {}
    for name, argv in _scenarios().items():
        out = cli.invoke(app, argv)
        found[name] = {"exit": out.exit_code, "output": out.output}
    found["hl_config"] = {"exit": 0, "output": profile_paths("hl").config.read_text("utf-8")}
    return found


def test_promote_cli_output_is_byte_identical_to_the_golden(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Seam: CLI memanggil `taos.cli.promote`; jam dipaku agar periode evaluasi deterministik.
    monkeypatch.setattr("taos.cli.promote", partial(promote, now=lambda: NOW))
    found = _run_all()
    if os.environ.get("TAOS_UPDATE_GOLDEN") == "1":  # pragma: no cover - sekali, sebelum refaktor
        GOLDEN.write_text(json.dumps(found, indent=2, ensure_ascii=False) + "\n", "utf-8")
    expected = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert found == expected
