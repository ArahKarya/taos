"""`taos board run --inline`: run dikerjakan di foreground tanpa daemon, pengaman sama."""

from collections.abc import Callable, Iterator, Mapping
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest
from typer.testing import CliRunner

from taos.cli import app
from taos.config.loader import load_config
from taos.config.profile import ProfilePaths, init_profile
from taos.journal import db
from taos.llm.scripted import ScriptedModelClient
from taos.pipeline.board import Board
from taos.pipeline.handlers import Handlers, TaskFailed
from taos.pipeline.inline import InlineOptions, drive, run_inline
from taos.pipeline.model import Claim, TaskSpec
from taos.pipeline.queries import get_run, recent_runs, run_tasks
from taos.pipeline.runner import BoardRunner
from taos.pipeline.runner import Budget as RunnerBudget
from taos.runtime import profile_lock
from tests.integration.pipeline.test_runner import BRIEF, say
from tests.integration.test_operator import FakeSource

CONFIG = (
    "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT, ETH/USDT]\n"
    "pipeline:\n  workers: 1\n"
)
cli = CliRunner()


@pytest.fixture
def paths() -> ProfilePaths:
    p = init_profile("demo").paths
    p.config.write_text(CONFIG, encoding="utf-8")
    return p


class _Lines:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def __call__(self, line: str) -> None:
        self.lines.append(line)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def _runs(paths: ProfilePaths) -> list[str]:
    with closing(db.open_database(paths.state_db, "state")) as conn:
        return [r.id for r in recent_runs(conn, 50)]


def _intents(paths: ProfilePaths) -> int:
    with closing(db.open_database(paths.trades_db, "trades")) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM order_intents").fetchone()[0])


FAST = InlineOptions(wait=timedelta(minutes=5), poll_s=0)


# --- pengaman ------------------------------------------------------------------------------


def test_inline_is_refused_while_the_daemon_holds_the_profile(paths: ProfilePaths) -> None:
    with profile_lock(paths):
        result = cli.invoke(app, ["board", "run", "scan-brief", "--profile", "demo", "--inline"])

    assert result.exit_code == 1
    assert "daemon" in result.output
    assert "taos board run scan-brief --profile demo" in result.output  # jalur antre tetap ada
    assert _runs(paths) == []  # tidak ada yang diantrikan maupun dikerjakan


def test_enqueue_only_still_works_while_the_daemon_runs(paths: ProfilePaths) -> None:
    with profile_lock(paths):
        result = cli.invoke(app, ["board", "run", "scan-brief", "--profile", "demo"])

    assert result.exit_code == 0
    assert len(_runs(paths)) == 1


def test_inline_outside_paper_needs_the_opt_in(paths: ProfilePaths) -> None:
    # B57: shadow/live_micro hanya dengan pipeline.inline_live (bawaan mati, perilaku lama).
    shadow = load_config(paths.config).model_copy(update={"mode": "shadow"})
    out = _Lines()

    code = run_inline(paths, shadow, "scan-brief", out, source=FakeSource())

    assert code == 1
    assert "pipeline.inline_live" in out.text
    assert _runs(paths) == []


def test_inline_respects_disabled_board(paths: ProfilePaths) -> None:
    paths.config.write_text(CONFIG.replace("workers: 1", "enabled: false"), encoding="utf-8")
    out = _Lines()

    code = run_inline(paths, load_config(paths.config), "scan-brief", out, source=FakeSource())

    assert code == 1
    assert "pipeline.enabled" in out.text


# --- eksekusi ------------------------------------------------------------------------------


def test_inline_runs_the_pipeline_and_labels_the_proposal(paths: ProfilePaths) -> None:
    model = ScriptedModelClient([say(BRIEF), say(BRIEF), say("BTC flat: watch only.")])
    out = _Lines()

    code = run_inline(paths, load_config(paths.config), "scan-brief", out, source=FakeSource(),
                      model=model, options=FAST)  # fmt: skip

    assert code == 0, out.text
    for key in ("scan", "ta1", "ta2", "final"):
        assert any(line.startswith(f"  {key} ") and "done" in line for line in out.lines), key
    assert "USULAN, BUKAN ORDER" in out.text
    assert "BTC flat: watch only." in out.text
    assert "Ini usulan, bukan order" in out.text
    assert _intents(paths) == 0  # tidak ada order dari papan
    offered = {t.name for c in model.calls for t in c["tools"]}  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType, reportGeneralTypeIssues]
    assert not offered & {"propose_order", "cancel_order", "delegate", "memory_write"}


def test_inline_without_llm_key_stops_after_the_scan(paths: ProfilePaths) -> None:
    out = _Lines()

    code = run_inline(paths, load_config(paths.config), "scan-brief", out, source=FakeSource(),
                      options=FAST)  # fmt: skip

    assert code == 1
    assert "analyst_brief" in out.text
    assert "daemon" in out.text  # sisa tugas tetap di papan untuk daemon
    (run_id,) = _runs(paths)
    with closing(db.open_database(paths.state_db, "state")) as conn:
        states = {t.key: t.status for t in run_tasks(conn, run_id)}
    assert states == {"scan": "done", "ta1": "ready", "ta2": "ready", "final": "pending"}


# --- loop drive (handler tiruan, jam tiruan) -----------------------------------------------


class _Scan:
    kind = "market_scan"
    uses_llm = False
    toolsets = ("market",)

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.seen: list[str] = []

    def run(self, claim: Claim) -> Mapping[str, object]:
        self.seen.append(claim.run_id)
        if self.fail:
            raise TaskFailed("venue timeout")
        return {"top": []}


class _Brief(_Scan):
    kind = "analyst_brief"
    uses_llm = True
    toolsets = ("market",)


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 11, 8, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += timedelta(seconds=max(seconds, 1))


@pytest.fixture
def board(paths: ProfilePaths) -> Iterator[Board]:
    b = Board.open(paths.state_db)
    yield b
    b.close()


def _sync(target: object, _name: str) -> object:
    target()  # pyright: ignore[reportCallIssue]
    return None


def _runner(
    paths: ProfilePaths,
    handlers: Handlers,
    run_id: str,
    clock: _Clock,
    budget: RunnerBudget | None = None,
) -> BoardRunner:
    return BoardRunner(paths.state_db, handlers, lease=timedelta(minutes=5), workers=1,
                       spawn=_sync, only_run=run_id, clock=clock, budget=budget)  # fmt: skip


def test_drive_claims_only_its_own_run(paths: ProfilePaths, board: Board) -> None:
    other = board.create_run("other", [TaskSpec("s", "market_scan")], trigger="cli:a")
    mine = board.create_run("mine", [TaskSpec("s", "market_scan")], trigger="cli:b")
    assert other is not None
    assert mine is not None
    scan, clock, out = _Scan(), _Clock(), _Lines()
    handlers = Handlers.of(scan)

    code = drive(_runner(paths, handlers, mine, clock), paths.state_db, mine, out,
                 handlers=handlers, budget=lambda: None, clock=clock, sleep=clock.sleep,
                 options=FAST)  # fmt: skip

    assert code == 0
    assert scan.seen == [mine]
    other_run = get_run(board.connection, other)
    assert other_run is not None
    assert other_run.status == "running"


def test_drive_stops_when_budget_is_used_up(paths: ProfilePaths, board: Board) -> None:
    specs = [TaskSpec("scan", "market_scan"), TaskSpec("ta", "analyst_brief", after=("scan",))]
    run_id = board.create_run("p", specs, trigger="cli:c")
    assert run_id is not None
    brief, clock, out = _Brief(), _Clock(), _Lines()
    handlers = Handlers.of(_Scan(), brief)
    used_up: Callable[[], str | None] = lambda: "LLM budget for today is used up"  # noqa: E731

    code = drive(_runner(paths, handlers, run_id, clock, used_up), paths.state_db, run_id, out,
                 handlers=handlers, budget=used_up,
                 clock=clock, sleep=clock.sleep, options=FAST)  # fmt: skip

    assert code == 1
    assert brief.seen == []  # tidak ada panggilan LLM saat budget habis
    assert "budget" in out.text
    assert {t.key: t.status for t in run_tasks(board.connection, run_id)} == {
        "scan": "done", "ta": "ready"
    }  # fmt: skip


def test_drive_gives_up_at_the_deadline(paths: ProfilePaths, board: Board) -> None:
    run_id = board.create_run("p", [TaskSpec("s", "market_scan", max_attempts=50)], trigger="cli:d")
    assert run_id is not None
    clock, out = _Clock(), _Lines()
    handlers = Handlers.of(_Scan(fail=True))
    options = InlineOptions(wait=timedelta(minutes=2), poll_s=5)

    code = drive(_runner(paths, handlers, run_id, clock), paths.state_db, run_id, out,
                 handlers=handlers, budget=lambda: None, clock=clock, sleep=clock.sleep,
                 options=options)  # fmt: skip

    assert code == 1
    assert "gave up waiting" in out.text.lower()
    run = get_run(board.connection, run_id)
    assert run is not None
    assert run.status == "running"  # tetap di papan untuk daemon
