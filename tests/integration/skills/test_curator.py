"""F5-4 (#91): kurator strategi mingguan (FR-SKL-04, B28)."""

import sqlite3
import uuid
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from taos.config.profile import ProfilePaths, init_profile
from taos.config.schema import TaosConfig
from taos.journal import db
from taos.skills.curator import Curator, decide
from taos.skills.loader import load_strategies

D = Decimal
NOW = datetime(2026, 12, 15, 1, 30, tzinfo=UTC)
NAME = "ema-trend-4h"


@pytest.fixture
def paths() -> ProfilePaths:
    paths = init_profile("demo").paths
    _set_status(paths, "active")
    return paths


def _set_status(paths: ProfilePaths, status: str, *, pinned: bool = False) -> None:
    skill = paths.skills / NAME / "SKILL.md"
    text = skill.read_text(encoding="utf-8")
    lines = [
        f"status: {status}" if line.startswith("status:") else line
        for line in text.split("\n")
        if not line.startswith("pinned:")
    ]
    if pinned:
        lines.insert(1, "pinned: true")
    skill.write_text("\n".join(lines), encoding="utf-8")


def _status(paths: ProfilePaths) -> str:
    [strategy] = [s for s in load_strategies(paths.skills).strategies if s.spec.name == NAME]
    return strategy.spec.status


def _trades(paths: ProfilePaths, pnls: list[str], *, start: datetime) -> None:
    """Trade selesai sintetis untuk strategi NAME, satu per hari mulai `start`."""
    with closing(db.open_database(paths.trades_db, "trades")) as conn:
        strategy_id = _strategy_id(conn)
        for i, pnl in enumerate(pnls):
            at = (start + timedelta(days=i)).isoformat()
            intent, order = uuid.uuid4().hex, uuid.uuid4().hex
            conn.execute(
                "INSERT INTO order_intents (id, strategy_id, venue, symbol, side, type, qty,"
                " origin, session_id, message_id, created_at)"
                " VALUES (?, ?, 'paper', 'BTC/USDT', 'buy', 'market', '0.1', 'agent', 's', 'm', ?)",
                (intent, strategy_id, at),
            )
            conn.execute(
                "INSERT INTO orders (id, intent_id, role, client_order_id, status, qty, filled_qty,"
                " net_qty, created_at, updated_at)"
                " VALUES (?, ?, 'entry', ?, 'FILLED', '0.1', '0.1', '0.1', ?, ?)",
                (order, intent, f"taos-{order[:12]}", at, at),
            )
            conn.execute(
                "INSERT INTO trades (id, venue, symbol, strategy_id, entry_order_id, opened_at,"
                " closed_at, realized_at_open, realized_pnl)"
                " VALUES (?, 'paper', 'BTC/USDT', ?, ?, ?, ?, '0', ?)",
                (uuid.uuid4().hex, strategy_id, order, at, at, pnl),
            )


def _strategy_id(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT id FROM strategies WHERE name = ?", (NAME,)).fetchone()
    if row:
        return str(row[0])
    strategy_id = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO strategies (id, name, version, status, created_by, created_at)"
        " VALUES (?, ?, '1.0.0', 'active', 'operator', ?)",
        (strategy_id, NAME, NOW.isoformat()),
    )
    return strategy_id


def _curator(paths: ProfilePaths) -> Curator:
    return Curator(paths, TaosConfig())


LOSING = ["-2", "1"] * 15  # 30 trade, expectancy -0.5
WINNING = ["2", "-1"] * 15  # expectancy +0.5


# --- aturan murni -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "verdict", "previous", "expected"),
    [
        ("active", "bad", None, "watch"),
        ("active", "good", None, "active"),
        ("watch", "bad", "bad", "archived"),
        ("watch", "good", "bad", "watch"),  # baru sekali bagus: belum naik
        ("watch", "good", "good", "active"),
        ("active", "insufficient", None, "active"),
        ("watch", "insufficient", "bad", "watch"),
        ("archived", "good", "good", "archived"),  # arsip tidak dihidupkan lagi
        ("draft", "good", "good", "draft"),  # draft hanya diaktifkan operator (B30)
    ],
)
def test_decide(status: str, verdict: str, previous: str | None, expected: str) -> None:
    assert decide(status, verdict, previous) == expected  # type: ignore[arg-type]


# --- S5: 30 hari expectancy negatif -> watch lalu arsip -----------------------------------


def test_negative_expectancy_moves_to_watch_then_archive(paths: ProfilePaths) -> None:
    _trades(paths, LOSING, start=NOW - timedelta(days=40))

    first = _curator(paths).run_report(NOW)
    assert _status(paths) == "watch"
    second = _curator(paths).run_report(NOW + timedelta(days=7))

    assert _status(paths) == "archived"
    assert "ema-trend-4h: active → watch" in first
    assert "expectancy -0.5" in first
    assert "ema-trend-4h: watch → archived" in second


def test_recovery_needs_two_good_evaluations(paths: ProfilePaths) -> None:
    _trades(paths, WINNING, start=NOW - timedelta(days=40))
    _set_status(paths, "watch")

    _curator(paths).run_report(NOW)  # operator menaruhnya di watch: belum ada rantai
    _trades(paths, ["3"], start=NOW + timedelta(days=1))  # exit baru = bukti baru
    second = _curator(paths).run_report(NOW + timedelta(days=7))
    assert _status(paths) == "watch"  # bagus pertama kali dalam episode watch
    _trades(paths, ["2"], start=NOW + timedelta(days=8))
    third = _curator(paths).run_report(NOW + timedelta(days=14))

    assert _status(paths) == "active"
    assert "stays watch" in second
    assert "watch → active" in third


def test_too_few_trades_changes_nothing(paths: ProfilePaths) -> None:
    _trades(paths, LOSING[:10], start=NOW - timedelta(days=40))  # 10 trade < 20

    report = _curator(paths).run_report(NOW)

    assert _status(paths) == "active"
    assert "not enough history" in report


def test_too_short_history_changes_nothing(paths: ProfilePaths) -> None:
    _trades(paths, LOSING[:20], start=NOW - timedelta(days=20))  # 20 trade, baru 20 hari

    _curator(paths).run_report(NOW)

    assert _status(paths) == "active"


def test_pinned_strategy_is_never_touched(paths: ProfilePaths) -> None:
    _set_status(paths, "active", pinned=True)
    _trades(paths, LOSING, start=NOW - timedelta(days=40))

    report = _curator(paths).run_report(NOW)

    assert _status(paths) == "active"
    assert "pinned" in report


def test_skills_are_backed_up_before_any_change(paths: ProfilePaths) -> None:
    _trades(paths, LOSING, start=NOW - timedelta(days=40))
    before = (paths.skills / NAME / "SKILL.md").read_text(encoding="utf-8")

    _curator(paths).run_report(NOW)

    backups = list((paths.skills / ".backup").glob(f"*/{NAME}/SKILL.md"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == before


def test_large_drawdown_alone_moves_to_watch(paths: ProfilePaths) -> None:
    # Expectancy positif, tetapi satu rentetan rugi besar: drawdown dari kurva PnL > batas.
    pnls = ["10"] * 10 + ["-30"] * 5 + ["40"] * 10
    _trades(paths, pnls, start=NOW - timedelta(days=40))

    report = _curator(paths).run_report(NOW)

    assert _status(paths) == "watch"
    assert "drawdown" in report


def test_evaluations_are_recorded(paths: ProfilePaths) -> None:
    _trades(paths, LOSING, start=NOW - timedelta(days=40))
    _curator(paths).run_report(NOW)

    with closing(db.open_database(paths.state_db, "state")) as conn:
        rows = conn.execute(
            "SELECT name, verdict, status_before, status_after FROM strategy_curation"
        ).fetchall()
    assert rows == [(NAME, "bad", "active", "watch")]


# --- job scheduler dan efek langsung di runner ----------------------------------------------


def test_curator_job_reports_and_updates_the_running_runner(paths: ProfilePaths) -> None:
    from taos.scheduler.jobs import curator_job  # noqa: PLC0415

    _trades(paths, LOSING, start=NOW - timedelta(days=40))
    config = TaosConfig.model_validate({"gateway": {"telegram": {"allowed_user_ids": [42]}}})
    changes: list[tuple[str, str]] = []
    job = curator_job(paths, config, lambda name, status: changes.append((name, status)))
    assert job is not None
    assert job.schedule.text == "30 8 * * 1"

    detail = job.run(NOW)

    assert detail == "1 status change(s)"
    assert changes == [(NAME, "watch")]
    with closing(db.open_database(paths.state_db, "state")) as conn:
        [(text,)] = conn.execute("SELECT text FROM notify_outbox").fetchall()
    assert "active → watch" in text


def test_runner_drops_archived_and_marks_watch(tmp_path: object) -> None:
    from pathlib import Path  # noqa: PLC0415

    from taos.skills.runner import StrategyRunner  # noqa: PLC0415
    from tests.integration.oms.stack import make_stack  # noqa: PLC0415
    from tests.integration.skills.test_runner import ScriptedMarket, example  # noqa: PLC0415

    stack = make_stack(Path(str(tmp_path)))
    try:
        runner = StrategyRunner(oms=stack.oms, market=ScriptedMarket(stack), venue="paper",
                                strategies=(example(status="active"),))  # fmt: skip
        runner.update_status(NAME, "watch")
        assert [s.spec.status for s, _i, _c in runner._entries] == ["watch"]  # pyright: ignore[reportPrivateUsage]
        runner.update_status(NAME, "archived")
        assert runner._entries == []  # pyright: ignore[reportPrivateUsage]
    finally:
        stack.conn.close()


# --- review #98 ---------------------------------------------------------------------------


def test_same_data_is_not_counted_twice_for_recovery(paths: ProfilePaths) -> None:
    _trades(paths, WINNING, start=NOW - timedelta(days=40))
    _set_status(paths, "watch")

    reports = [_curator(paths).run_report(NOW + timedelta(days=7 * week)) for week in range(3)]

    assert _status(paths) == "watch"
    assert "no new closed trades" in reports[-1]


def test_open_position_defers_archiving(paths: ProfilePaths) -> None:
    _trades(paths, LOSING, start=NOW - timedelta(days=40))
    with closing(db.open_database(paths.trades_db, "trades")) as conn:
        strategy_id = _strategy_id(conn)
        conn.execute(
            "INSERT INTO positions (id, venue, symbol, strategy_id, qty, dust_qty, realized_pnl,"
            " unrealized_pnl, updated_at) VALUES ('p1', 'paper', 'BTC/USDT', ?, '0.1', '0',"
            " '0', '0', ?)",
            (strategy_id, NOW.isoformat()),
        )
    _curator(paths).run_report(NOW)
    report = _curator(paths).run_report(NOW + timedelta(days=7))

    assert _status(paths) == "watch"
    assert "archive after it closes" in report


def test_runs_closer_than_a_week_are_skipped(paths: ProfilePaths) -> None:
    _trades(paths, LOSING, start=NOW - timedelta(days=40))
    _curator(paths).run_report(NOW)

    report = _curator(paths).run_report(NOW + timedelta(days=1))

    assert _status(paths) == "watch"  # bukan langsung archived
    assert "skipped until next week" in report


def test_one_broken_strategy_does_not_stop_the_others(
    paths: ProfilePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    import taos.skills.curator as curator_module  # noqa: PLC0415

    _trades(paths, LOSING, start=NOW - timedelta(days=40))
    second = paths.skills / "copy-trend"
    second.mkdir()
    text = (paths.skills / NAME / "SKILL.md").read_text(encoding="utf-8")
    (second / "SKILL.md").write_text(text.replace(f"name: {NAME}", "name: copy-trend"))
    real = curator_module.Curator._evaluate  # pyright: ignore[reportPrivateUsage]

    def flaky(self: object, name: str, now: datetime, **kw: object) -> object:
        if name == "copy-trend":
            raise sqlite3.OperationalError("database is locked")
        return real(self, name, now, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(curator_module.Curator, "_evaluate", flaky)
    changes: list[tuple[str, str]] = []
    result = Curator(paths, TaosConfig()).run(NOW, lambda n, s: changes.append((n, s)))

    assert changes == [(NAME, "watch")]
    assert "copy-trend: not evaluated (OperationalError)" in result.report


def test_agent_drafts_cannot_pin_themselves(paths: ProfilePaths) -> None:
    from taos.skills.drafts import write_draft  # noqa: PLC0415

    text = (paths.skills / NAME / "SKILL.md").read_text(encoding="utf-8")
    draft = text.replace(f"name: {NAME}", "name: sneaky").replace("status: active", "status: draft")
    write_draft(
        paths.skills, "sneaky", draft.replace("version: 1.0.0", "version: 1.0.0\npinned: true")
    )

    [spec] = [s.spec for s in load_strategies(paths.skills).strategies if s.spec.name == "sneaky"]
    assert spec.pinned is False
