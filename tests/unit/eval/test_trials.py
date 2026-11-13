"""Q1 §2: registri percobaan per strategi (append-only, dedup per spec + grid)."""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from taos.eval.trials import (
    Trial,
    count_trials,
    count_trials_with,
    grid_key,
    list_trials,
    record_trial,
    spec_sha,
)
from taos.journal import db

NOW = datetime(2026, 11, 13, tzinfo=UTC)


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    return db.open_database(tmp_path / "state.db", "state")


def _trial(spec: str = "a", grid: str = "", configs: int = 1, kind: str = "run") -> Trial:
    return Trial(strategy="ema", spec_sha=spec_sha(spec), grid_key=grid, configs=configs,
                 kind=kind, source="cli", period="2026-01-01/2026-06-01")  # type: ignore[arg-type]  # fmt: skip


def test_unknown_strategy_counts_as_one(conn: sqlite3.Connection) -> None:
    assert count_trials(conn, "ema") == 1


def test_distinct_configs_are_summed_and_reruns_are_not(conn: sqlite3.Connection) -> None:
    record_trial(conn, _trial("a"), now=NOW)
    record_trial(conn, _trial("a"), now=NOW)  # rerun sama persis: bukan hipotesis baru
    record_trial(conn, _trial("b"), now=NOW)
    record_trial(conn, _trial("b", grid=grid_key({"stop.mult": ["2", "1.5"]}), configs=6,
                              kind="walkforward"), now=NOW)  # fmt: skip
    record_trial(conn, _trial("b", grid=grid_key({"stop.mult": ["1.5", "2"]}), configs=6,
                              kind="sweep"), now=NOW)  # fmt: skip

    assert count_trials(conn, "ema") == 1 + 1 + 6
    assert count_trials(conn, "other") == 1
    rows = list_trials(conn, "ema")
    assert len(rows) == 5
    assert rows[0]["kind"] == "run"


def test_grid_key_is_canonical() -> None:
    assert grid_key({}) == ""
    assert grid_key({"b": ["2", "1"], "a": ["x"]}) == grid_key({"a": ["x"], "b": ["1", "2"]})


def test_schema_rejects_bad_rows(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        record_trial(conn, _trial(configs=0), now=NOW)
    with pytest.raises(sqlite3.IntegrityError):
        record_trial(conn, _trial(kind="guess"), now=NOW)


def test_count_with_includes_a_new_attempt_once(conn: sqlite3.Connection) -> None:
    assert count_trials_with(conn, _trial("a", configs=1)) == 1
    record_trial(conn, _trial("a"), now=NOW)
    record_trial(conn, _trial("b", grid="x=1,2", configs=2), now=NOW)

    assert count_trials_with(conn, _trial("a")) == 3  # sudah tercatat: tidak menambah
    assert count_trials_with(conn, _trial("c", grid="y=1,2,3", configs=3)) == 6
    assert count_trials(conn, "ema") == 3  # hanya membaca
