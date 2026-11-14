"""`taos run`: strategi aktif berjalan di runtime paper sampai dihentikan."""

import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from typer.testing import CliRunner

from taos.cli import app
from taos.config.profile import ProfilePaths, init_profile
from taos.domain.types import Candle
from taos.run import RunOptions, run_profile
from taos.runtime import profile_lock
from tests.integration.skills.test_runner import CROSS_UP
from tests.integration.test_operator import FakeSource

D = Decimal
DUE = datetime(2026, 11, 2, 4, 5, tzinfo=UTC)  # cocok dengan "5 */4 * * *"
runner_cli = CliRunner()


class CrossSource(FakeSource):
    """Candle 4h dengan persilangan EMA20/50 di candle tertutup terakhir."""

    def candles(
        self, symbol: str, timeframe: str, since: object = None, limit: int = 500
    ) -> list[Candle]:
        if timeframe != "4h":
            return super().candles(symbol, timeframe, since, limit)
        start = datetime(2026, 1, 1, tzinfo=UTC)
        rows = [
            Candle("binance", symbol, "4h", start + timedelta(hours=4 * i), c, c + D("0.5"),
                   c - D("0.5"), c, D(10))
            for i, c in enumerate(CROSS_UP)
        ]  # fmt: skip
        return rows[-limit:]


def _profile(*, activate: bool = True) -> ProfilePaths:
    paths = init_profile("demo").paths
    paths.config.write_text(
        "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n", encoding="utf-8"
    )
    skill = paths.skills / "ema-trend-4h" / "SKILL.md"
    if activate:
        skill.write_text(
            skill.read_text(encoding="utf-8").replace("status: draft", "status: active"),
            encoding="utf-8",
        )
    return paths


def _position(paths: ProfilePaths) -> tuple[str, str] | None:
    conn = sqlite3.connect(paths.trades_db)
    try:
        return conn.execute("SELECT qty, stop_price FROM positions WHERE qty != '0'").fetchone()
    finally:
        conn.close()


def _run_in_thread(
    paths: ProfilePaths, *, until: str = "", **kwargs: object
) -> tuple[list[str], int]:
    stop = threading.Event()
    output: list[str] = []
    codes: list[int] = []
    thread = threading.Thread(
        target=lambda: codes.append(
            run_profile(RunOptions("demo", tick_interval_s=0.01), write=output.append,
                        stop=stop, clock=lambda: DUE, **kwargs)  # type: ignore[arg-type]
        )
    )  # fmt: skip
    thread.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not codes:
        if _position(paths) is not None or (until and any(until in line for line in output)):
            break
        time.sleep(0.05)
    stop.set()
    thread.join(10)
    return output, codes[0]


def test_init_ships_example_strategy_as_draft() -> None:
    paths = init_profile("demo").paths

    text = (paths.skills / "ema-trend-4h" / "SKILL.md").read_text(encoding="utf-8")

    assert "status: draft" in text
    assert oct(paths.skills.stat().st_mode & 0o777) == "0o700"


def test_run_executes_active_strategy_on_paper() -> None:
    paths = _profile()

    output, code = _run_in_thread(paths, market_source=CrossSource())

    assert code == 0, output
    assert any("Active strategies: ema-trend-4h" in line for line in output)
    assert any("ema-trend-4h BTC/USDT: submitted" in line for line in output), output
    position = _position(paths)
    assert position is not None
    assert D(position[0]) > 0
    assert D(position[1]) < D("100.01")
    assert output[-1].startswith("Stopped.")
    with profile_lock(paths):  # lock dilepas saat run selesai
        pass


def test_run_without_active_strategies_keeps_runtime_up() -> None:
    paths = _profile(activate=False)

    output, code = _run_in_thread(paths, until="No active", market_source=CrossSource())

    assert code == 0
    # Enam contoh bawaan `taos init` (ema-trend-4h, ema-trend-perps-4h, regime-ema-trend-4h,
    # bollinger-reversion-1h, donchian-turtle-perps-1d, macd-cross-vol-target-4h), semuanya draft.
    assert any("No active strategies (6 loaded)" in line for line in output)
    assert _position(paths) is None


def test_bad_strategy_is_skipped_with_reason() -> None:
    paths = _profile()
    broken = paths.skills / "broken" / "SKILL.md"
    broken.parent.mkdir()
    broken.write_text("---\nname: broken\n---\n", encoding="utf-8")

    output, code = _run_in_thread(paths, market_source=CrossSource())

    assert code == 0
    assert any(line.startswith("Skipped strategy broken:") for line in output)


def test_loosening_strategy_refuses_to_start() -> None:
    paths = _profile()
    skill = paths.skills / "ema-trend-4h" / "SKILL.md"
    skill.write_text(
        skill.read_text(encoding="utf-8").replace(
            "timeframe: 4h", "timeframe: 4h\nrisk_overrides: { max_order_pct: 50 }"
        ),
        encoding="utf-8",
    )
    output: list[str] = []

    code = run_profile(RunOptions("demo"), write=output.append, market_source=CrossSource())

    assert code == 1
    assert any("strategy setup refused" in line and "loosen" in line for line in output)
    with profile_lock(paths):
        pass


def test_llm_strategy_without_key_fails_clearly() -> None:
    paths = _profile()
    skill = paths.skills / "ema-trend-4h" / "SKILL.md"
    skill.write_text(
        skill.read_text(encoding="utf-8").replace(
            "decision_mode: script", "decision_mode: llm_filter"
        ),
        encoding="utf-8",
    )
    output: list[str] = []

    code = run_profile(RunOptions("demo"), write=output.append, market_source=CrossSource())

    assert code == 1
    assert any("LLM strategies need the provider key" in line for line in output), output


def test_busy_profile_and_missing_profile() -> None:
    paths = _profile()
    output: list[str] = []

    with profile_lock(paths):
        busy = run_profile(RunOptions("demo"), write=output.append, market_source=CrossSource())
    missing = run_profile(RunOptions("ghost"), write=output.append)

    assert (busy, missing) == (1, 1)
    assert any("in use by another process" in line for line in output)
    assert any("profile 'ghost' not found" in line for line in output)


def test_live_mode_refused_and_cli_wiring() -> None:
    paths = _profile()
    paths.config.write_text(
        "mode: live\n" + paths.config.read_text(encoding="utf-8"), encoding="utf-8"
    )

    result = runner_cli.invoke(app, ["run", "--profile", "demo"])

    assert result.exit_code == 1
    assert "Error:" in result.output


def test_startup_crash_is_reported_not_raised(tmp_path: Path) -> None:
    class Exploding(CrossSource):
        def quote(self, symbol: str) -> object:  # type: ignore[override]
            raise RuntimeError("boom")

    _profile()
    output: list[str] = []

    code = run_profile(RunOptions("demo"), write=output.append, market_source=Exploding())  # type: ignore[arg-type]

    del tmp_path
    assert code == 1
    assert any("runtime failed to start" in line for line in output), output
