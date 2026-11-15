"""CLI `taos data` dan runner: status, backfill (palsu), export CSV, lock penulis."""

import json
from functools import partial
from pathlib import Path

import pytest
from typer.testing import CliRunner

from taos.cli import app
from taos.datahub import cli as hub_cli
from taos.datahub.errors import DataHubError
from taos.datahub.export import export_csv, verify_series
from taos.datahub.lock import writer_lock
from taos.datahub.names import Month, hub_root
from taos.datahub.runner import SyncPlan, run_sync, series_to_sync
from taos.datahub.store import HubStore
from taos.datahub.sync import Event, Syncer
from taos.datahub.targets import Target
from tests.unit.datahub.fakes import NOW, FakeArchives, FakeRest, hour_csv
from tests.unit.datahub.helpers import ms_of

cli = CliRunner()
FIRST = ms_of(2024, 2, 1)
TARGET = Target("binance", "BTC/USDT", ("1h", "1d", "1m"))


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("TAOS_HOME", str(tmp_path))
    return tmp_path


def _factory(store: HubStore, progress: object) -> Syncer:
    rest = FakeRest()
    rest.add("BTC/USDT", "1h", FIRST, ms_of(2024, 3, 10, 12))
    archives = FakeArchives({(False, "2024-02"): hour_csv(FIRST, 29 * 24)})
    return Syncer(
        store,
        archives,
        rest,
        clock=lambda: NOW,
        progress=progress,  # type: ignore[arg-type]
    )


def test_series_are_ordered_coarse_first_and_filtered() -> None:
    plan = SyncPlan((TARGET,))
    assert series_to_sync(plan) == [("BTC/USDT", "1d"), ("BTC/USDT", "1h"), ("BTC/USDT", "1m")]
    assert series_to_sync(SyncPlan((TARGET,), timeframe="1h")) == [("BTC/USDT", "1h")]
    assert series_to_sync(SyncPlan((TARGET,), symbol="ETH/USDT"))[0] == ("ETH/USDT", "1d")


def test_series_filter_rejects_unsafe_input() -> None:
    for plan in (SyncPlan((TARGET,), symbol="../x"), SyncPlan((TARGET,), timeframe="3m")):
        with pytest.raises(DataHubError):
            series_to_sync(plan)


def test_run_sync_syncs_the_selected_series_under_the_lock(home: Path) -> None:
    events: list[Event] = []
    results = run_sync(
        SyncPlan((TARGET,), timeframe="1h"), progress=events.append, factory=_factory
    )
    assert [(r.symbol, r.timeframe, r.status) for r in results] == [("BTC/USDT", "1h", "ok")]
    assert (hub_root(home) / "binance" / "BTC-USDT" / "1h" / "2024-02.parquet").is_file()
    assert events


def test_run_sync_refuses_while_another_writer_holds_the_lock(home: Path) -> None:
    from taos.datahub.errors import HubBusyError  # noqa: PLC0415

    with writer_lock(hub_root(home)), pytest.raises(HubBusyError):
        run_sync(SyncPlan((TARGET,)), factory=_factory)


def test_refresh_only_skips_series_that_were_never_backfilled(home: Path) -> None:
    results = run_sync(SyncPlan((TARGET,), timeframe="1h", refresh_only=True), factory=_factory)
    assert results == []
    run_sync(SyncPlan((TARGET,), timeframe="1h"), factory=_factory)
    again = run_sync(SyncPlan((TARGET,), timeframe="1h", refresh_only=True), factory=_factory)
    assert [r.status for r in again] == ["ok"]


def test_budget_exhausted_before_the_next_series_stops_the_run() -> None:
    ticks = iter([0.0, 0.0, 99.0])
    results = run_sync(
        SyncPlan((TARGET,), budget_s=10), factory=_factory, monotonic=lambda: next(ticks, 99.0)
    )
    assert len(results) == 1


def test_status_on_an_empty_hub_lists_configured_series_and_hint() -> None:
    out = cli.invoke(app, ["data", "status"])
    assert out.exit_code == 0
    assert "BTC/USDT" in out.output
    assert "no data yet" in out.output


def test_backfill_then_status_and_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hub_cli, "run_sync", partial(run_sync, factory=_factory))
    result = cli.invoke(app, ["data", "backfill", "--symbol", "BTC/USDT", "--timeframe", "1h"])
    assert result.exit_code == 0, result.output
    assert "done: 1 series" in result.output
    status = cli.invoke(app, ["data", "status", "--json"])
    rows = json.loads(status.output)
    row = next(r for r in rows if r["timeframe"] == "1h")
    assert row["symbol"] == "BTC/USDT"
    assert row["candles"] > 0
    verified = cli.invoke(app, ["data", "status", "--verify"])
    assert verified.exit_code == 0
    assert "verify BTC/USDT 1h: OK" in verified.output


def test_backfill_progress_json_lines_carry_only_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hub_cli, "run_sync", partial(run_sync, factory=_factory))
    result = cli.invoke(
        app, ["data", "backfill", "--symbol", "BTC/USDT", "--timeframe", "1h", "--progress-json"]
    )
    lines = [json.loads(x) for x in result.output.splitlines() if x.startswith("{")]
    assert {"kind", "symbol", "timeframe", "month", "status", "rows", "error"} == set(lines[0])
    assert any(x["kind"] == "series" for x in lines)


def test_backfill_exits_3_when_busy(home: Path) -> None:
    with writer_lock(hub_root(home)):
        result = cli.invoke(app, ["data", "backfill", "--symbol", "BTC/USDT", "--timeframe", "1h"])
    assert result.exit_code == hub_cli.EXIT_BUSY


def test_backfill_rejects_a_bad_since_date() -> None:
    result = cli.invoke(app, ["data", "backfill", "--since", "yesterday"])
    assert result.exit_code != 0


def test_export_writes_exact_decimals_and_refuses_to_overwrite(home: Path, tmp_path: Path) -> None:
    run_sync(SyncPlan((TARGET,), timeframe="1h"), factory=_factory)
    out = tmp_path / "btc.csv"
    args = ["data", "export", "--symbol", "BTC/USDT", "--timeframe", "1h",
            "--from", "2024-02-10", "--to", "2024-02-11", "--csv", str(out)]  # fmt: skip
    first = cli.invoke(app, args)
    assert first.exit_code == 0, first.output
    lines = out.read_text().splitlines()
    assert lines[0] == "open_time,open,high,low,close,volume"
    assert len(lines) == 25
    assert (
        lines[1]
        == "2024-02-10T00:00:00Z,100.00000000,102.50000000,99.50000000,101.00000000,12.50000000"
    )
    assert cli.invoke(app, args).exit_code == 1  # tidak menimpa
    assert cli.invoke(app, [*args, "--force"]).exit_code == 0


def test_export_failure_leaves_no_partial_file(home: Path, tmp_path: Path) -> None:
    out = tmp_path / "x.csv"
    with pytest.raises(DataHubError):
        export_csv(HubStore(hub_root(home)), "binance", "BTC/USDT", "1h",
                   start=NOW, end=NOW, path=out)  # fmt: skip
    assert not out.exists()
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".")] == []


def test_verify_reports_gaps_and_corruption(home: Path) -> None:
    run_sync(SyncPlan((TARGET,), timeframe="1h"), factory=_factory)
    store = HubStore(hub_root(home))
    assert verify_series(store, "binance", "BTC/USDT", "1h").error is None
    store.month_path("binance", "BTC/USDT", "1h", Month(2024, 2)).write_bytes(b"junk")
    assert verify_series(store, "binance", "BTC/USDT", "1h").error is not None
