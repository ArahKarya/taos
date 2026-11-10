"""S5 (PRD 4, F5-7 #94): setelah 30 hari, kurator mengarsipkan strategi berexpectancy negatif
dan melaporkannya. Dijalankan lewat job scheduler mingguan, sama seperti di `taos run`."""

from contextlib import closing
from datetime import UTC, datetime, timedelta

from taos.config.profile import init_profile
from taos.config.schema import TaosConfig
from taos.journal import db
from taos.scheduler.jobs import curator_job
from taos.skills.loader import load_strategies
from tests.integration.skills.test_curator import (  # pyright: ignore[reportPrivateUsage]
    LOSING,
    NAME,
    _set_status,
    _trades,
)

OPERATOR = 42
MONDAY = datetime(2026, 12, 14, 1, 30, tzinfo=UTC)  # Senin 08:30 WIB


def _status(skills: object) -> str:
    from pathlib import Path  # noqa: PLC0415

    [strategy] = [s for s in load_strategies(Path(str(skills))).strategies if s.spec.name == NAME]
    return strategy.spec.status


def test_s5_negative_expectancy_is_archived_and_reported() -> None:
    paths = init_profile("demo").paths
    _set_status(paths, "active")
    _trades(paths, LOSING, start=MONDAY - timedelta(days=35))  # 30 trade, 35 hari
    config = TaosConfig.model_validate({"gateway": {"telegram": {"allowed_user_ids": [OPERATOR]}}})
    changes: list[tuple[str, str]] = []
    job = curator_job(paths, config, lambda name, status: changes.append((name, status)))
    assert job is not None
    assert job.schedule.next_after(MONDAY - timedelta(minutes=1)) == MONDAY

    job.run(MONDAY)
    job.run(MONDAY + timedelta(days=7))

    assert _status(paths.skills) == "archived"
    assert changes == [(NAME, "watch"), (NAME, "archived")]
    with closing(db.open_database(paths.state_db, "state")) as conn:
        rows = conn.execute(
            "SELECT text FROM notify_outbox WHERE chat_id = ? ORDER BY id", (OPERATOR,)
        ).fetchall()
    reports = [str(r[0]) for r in rows]
    assert "active → watch" in reports[0]
    assert "watch → archived" in reports[1]
    assert "expectancy -0.5" in reports[1]
    backups = list((paths.skills / ".backup").glob(f"*/{NAME}/SKILL.md"))
    assert len(backups) == 2  # backup sebelum tiap perubahan
