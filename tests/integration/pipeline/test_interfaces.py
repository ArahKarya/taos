"""Antarmuka papan: template di profil, scheduler, CLI `taos board`, Telegram `/board`."""

import time
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from typer.testing import CliRunner

from taos.cli import app
from taos.config.loader import ConfigError, load_config
from taos.config.profile import ProfilePaths, init_profile
from taos.gateway.base import IncomingMessage
from taos.gateway.commands import CommandRouter
from taos.pipeline.board import Board
from taos.pipeline.queries import recent_runs
from taos.pipeline.template import TemplateError, load_template
from taos.rpc.handlers import DaemonControl
from taos.runtime import TradingRuntime, build_paper_runtime
from taos.scheduler.daemon import build_jobs
from tests.integration.test_operator import FakeSource

OPERATOR = 42
BASE = (
    "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n"
    f"gateway:\n  telegram:\n    allowed_user_ids: [{OPERATOR}]\n"
)
TEMPLATE = """\
description: majors
tasks:
  - {key: scan, kind: market_scan, payload: {timeframe: 4h, lookback: 6, top: 1}}
  - {key: ta1, kind: analyst_brief, after: [scan], payload: {role: technical_scanner, pick: 1}}
  - key: news
    kind: analyst_brief
    payload: {role: macro_news, symbol: BTC/USDT, topic: regulation}
  - {key: final, kind: synthesis, after: [ta1, news], tolerate_failed: true}
"""
cli = CliRunner()


@pytest.fixture
def paths() -> ProfilePaths:
    paths = init_profile("demo").paths
    paths.config.write_text(BASE, encoding="utf-8")
    (paths.root / "pipelines").mkdir()
    (paths.root / "pipelines" / "majors.yaml").write_text(TEMPLATE, encoding="utf-8")
    return paths


@pytest.fixture
def runtime(paths: ProfilePaths) -> Iterator[TradingRuntime]:
    paths.config.write_text(
        BASE + "scheduler:\n  pipelines:\n    - {name: majors, every: 4h}\n"
        "    - {name: missing, cron: '0 9 * * *'}\n",
        encoding="utf-8",
    )
    rt = build_paper_runtime("demo", source=FakeSource(), with_cache=False)
    yield rt
    rt.close()


def _runs(paths: ProfilePaths) -> list[str]:
    board = Board.open(paths.state_db)
    try:
        return [f"{r.name}:{r.trigger.split(':')[0]}" for r in recent_runs(board.connection)]
    finally:
        board.close()


# --- template ------------------------------------------------------------------------------


def test_profile_template_loads_and_overrides_nothing_else(paths: ProfilePaths) -> None:
    template = load_template(paths.root, "majors")

    assert [t.key for t in template.tasks] == ["scan", "ta1", "news", "final"]
    assert template.tasks[0].payload["timeframe"] == "4h"


def test_unknown_template_names_the_expected_path(paths: ProfilePaths) -> None:
    with pytest.raises(TemplateError, match=r"pipelines/nope\.yaml"):
        load_template(paths.root, "nope")
    with pytest.raises(TemplateError, match="must match"):
        load_template(paths.root, "../etc")


def test_yaml_float_in_payload_is_rejected(paths: ProfilePaths) -> None:
    (paths.root / "pipelines" / "bad.yaml").write_text(
        "tasks:\n  - {key: s, kind: market_scan, payload: {top: 1.5}}\n", encoding="utf-8"
    )
    with pytest.raises(TemplateError, match="top"):
        load_template(paths.root, "bad")


# --- scheduler -----------------------------------------------------------------------------


def test_scheduled_pipeline_becomes_a_job_and_slot_is_idempotent(runtime: TradingRuntime) -> None:
    out: list[str] = []
    jobs = build_jobs(runtime.paths, runtime.config, runtime, desk=None, write=out.append)

    names = [j.name for j in jobs]
    assert "pipeline-majors" in names
    assert "pipeline-missing" not in names
    assert any("missing not scheduled" in line for line in out)
    job = next(j for j in jobs if j.name == "pipeline-majors")
    assert job.schedule.text == "4h"
    slot = datetime(2026, 11, 11, 8, tzinfo=UTC)

    assert job.run(slot).startswith("run p-")
    assert job.run(slot) == "run for this slot already exists"
    assert _runs(runtime.paths) == ["majors:schedule"]


@pytest.mark.parametrize(
    "entry",
    ["{name: x}", "{name: x, every: 4h, cron: '0 * * * *'}", "{name: x, every: 04h}",
     "{name: x, cron: 'bad cron'}", "{name: Bad, every: 1h}"],
)  # fmt: skip
def test_invalid_pipeline_schedules_are_config_errors(paths: ProfilePaths, entry: str) -> None:
    paths.config.write_text(BASE + f"scheduler:\n  pipelines:\n    - {entry}\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(paths.config)


def test_disabled_board_schedules_nothing(runtime: TradingRuntime) -> None:
    runtime.paths.config.write_text(
        BASE + "pipeline:\n  enabled: false\n"
        "scheduler:\n  pipelines:\n    - {name: majors, every: 4h}\n",
        encoding="utf-8",
    )
    config = load_config(runtime.paths.config)
    out: list[str] = []

    jobs = build_jobs(runtime.paths, config, runtime, desk=None, write=out.append)

    assert not [j for j in jobs if j.name.startswith("pipeline-")]
    assert any("pipeline.enabled is false" in line for line in out)


# --- CLI -----------------------------------------------------------------------------------


def test_cli_run_list_show_cancel(paths: ProfilePaths) -> None:
    queued = cli.invoke(app, ["board", "run", "majors", "--profile", "demo"])
    assert queued.exit_code == 0, queued.output
    assert "never an order" in queued.output
    run_id = queued.output.split("as ", 1)[1].split(".", 1)[0]

    listed = cli.invoke(app, ["board", "list", "--profile", "demo"])
    assert listed.exit_code == 0
    assert f"{run_id} majors · running" in listed.output

    shown = cli.invoke(app, ["board", "show", run_id, "--profile", "demo"])
    assert shown.exit_code == 0
    assert "scan [market_scan] ready 0/3" in shown.output
    assert "final [synthesis] pending 0/3 after ta1,news" in shown.output

    cancelled = cli.invoke(app, ["board", "cancel", run_id, "--profile", "demo"])
    assert cancelled.exit_code == 0
    assert "4 open task(s) cancelled" in cancelled.output
    again = cli.invoke(app, ["board", "cancel", run_id, "--profile", "demo"])
    assert "no open tasks" in again.output


def test_cli_errors_are_clear(paths: ProfilePaths) -> None:
    unknown = cli.invoke(app, ["board", "run", "nope", "--profile", "demo"])
    assert unknown.exit_code == 1
    assert "no pipeline 'nope'" in unknown.output
    missing = cli.invoke(app, ["board", "show", "p-0000", "--profile", "demo"])
    assert missing.exit_code == 1
    no_profile = cli.invoke(app, ["board", "list", "--profile", "ghost"])
    assert no_profile.exit_code == 1


def test_cli_builtin_template_without_profile_file(paths: ProfilePaths) -> None:
    result = cli.invoke(app, ["board", "run", "scan-brief", "--profile", "demo"])

    assert result.exit_code == 0, result.output
    assert _runs(paths) == ["scan-brief:cli"]


# --- Telegram ------------------------------------------------------------------------------


def test_telegram_board_is_read_only_summary(runtime: TradingRuntime) -> None:
    router = CommandRouter(DaemonControl(runtime), runtime.paths, allowed_user_ids=(OPERATOR,))

    def ask(text: str) -> str:
        sent = int(time.time())
        reply = router.handle(IncomingMessage(OPERATOR, OPERATOR, "private", text, sent))
        assert reply is not None
        return reply

    assert ask("/board") == "No pipeline runs yet."
    cli.invoke(app, ["board", "run", "majors", "--profile", "demo"])
    reply = ask("/board")
    assert "majors · running" in reply
    assert "/board" in ask("/help")
    assert _runs(runtime.paths) == ["majors:cli"]  # /board tidak membuat atau mengubah run
