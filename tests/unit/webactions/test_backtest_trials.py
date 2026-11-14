"""Q1 §2 (B64): job web memberi `--no-record` ke anak; DAEMON mencatat percobaan dari JSON anak."""

import io
import json
import logging
from contextlib import closing
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import IO, NoReturn, cast

import pytest

from taos.config.profile import ProfilePaths, init_profile
from taos.eval.trials import list_trials
from taos.journal import db
from taos.webactions import backtest_trials
from taos.webactions.backtests import BacktestJobs, build_argv, summary
from taos.webactions.service import Context

SHA = "ab" * 32
STRATEGY = "ema-trend-4h"


@dataclass
class _Child:
    out: bytes
    code: int = 0
    pid: int = 0
    returncode: int | None = None
    stdout: IO[bytes] | None = None
    stderr: IO[bytes] | None = field(default=None)

    def __post_init__(self) -> None:
        self.stdout, self.stderr = io.BytesIO(self.out), io.BytesIO(b"")

    def poll(self) -> int | None:
        self.returncode = self.code
        return self.code


def _result(**trial: object) -> dict[str, object]:
    block: dict[str, object] = {"spec_sha": SHA, "grid_key": "", "configs": 1, "kind": "run",
                                **trial}  # fmt: skip
    sig = {"status": "random_like", "p_adjusted": "0.4"}
    return {"strategy": STRATEGY, "from": "2026-08-01T00:00:00+00:00",
            "to": "2026-09-01T00:00:00+00:00", "metrics": {"trades": 3},
            "significance": sig, "trial": block}  # fmt: skip


def _ctx() -> Context:
    identity = SimpleNamespace(login="op", node="pi")
    return cast("Context", SimpleNamespace(profile="demo", action_id="a1", identity=identity))


def _job(result: object, *, code: int = 0, mode: str = "run") -> tuple[ProfilePaths, list[str]]:
    paths = init_profile("demo").paths
    argvs: list[str] = []

    def spawn(argv: object, _env: dict[str, str]) -> _Child:
        argvs.extend(cast("list[str]", argv))
        return _Child(json.dumps(result).encode(), code=code)

    jobs = BacktestJobs(paths, spawn=spawn)  # pyright: ignore[reportArgumentType]
    params: dict[str, object] = {"strategy": STRATEGY, "mode": mode, "from": "2026-08-01",
                                 "to": "2026-09-01"}  # fmt: skip
    if mode == "walkforward":
        params.update({"train": "8w", "test": "2w"})
    jobs.start(params, _ctx())
    jobs.close()
    return paths, argvs


def _rows(paths: ProfilePaths) -> list[dict[str, object]]:
    with closing(db.open_database(paths.state_db, "state")) as conn:
        return list_trials(conn)


@pytest.mark.parametrize("mode", ["run", "walkforward"])
def test_child_never_records(mode: str) -> None:
    params: dict[str, object] = {"strategy": "ema", "mode": mode, "from": "2026-01-01",
                                 "to": "2026-03-01", "train": "30d", "test": "7d"}  # fmt: skip
    if mode == "run":
        params = {k: v for k, v in params.items() if k not in {"train", "test"}}

    assert "--no-record" in build_argv("demo", params)


def test_daemon_records_the_web_trial_on_success() -> None:
    paths, argv = _job(_result())

    assert "--no-record" in argv
    rows = _rows(paths)
    assert len(rows) == 1
    row = rows[0]
    assert (row["strategy"], row["spec_sha"], row["source"], row["kind"]) == (
        STRATEGY, SHA, "web", "run",
    )  # fmt: skip
    assert row["period"] == "2026-08-01T00:00:00+00:00/2026-09-01T00:00:00+00:00"


def test_walkforward_trial_with_grid() -> None:
    paths, _ = _job(_result(kind="walkforward", grid_key="stop.mult=1,2", configs=2),
                    mode="walkforward")  # fmt: skip

    assert [(r["kind"], r["configs"], r["grid_key"]) for r in _rows(paths)] == [
        ("walkforward", 2, "stop.mult=1,2")
    ]


def test_failed_job_records_nothing() -> None:
    paths, _ = _job(_result(), code=1)

    assert _rows(paths) == []


@pytest.mark.parametrize(
    "bad",
    [
        {"spec_sha": "xyz"},
        {"spec_sha": "AB" * 32},
        {"configs": 0},
        {"configs": True},
        {"configs": "2"},
        {"configs": 201},
        {"kind": "sweep"},
        {"kind": "walkforward"},  # job run yang mengaku walk-forward
        {"grid_key": 5},
        {"grid_key": "x" * 5000},
        {"grid_key": "stop.mult=\ud800"},  # review M1: surrogate tunggal, tak bisa di-UTF-8
        {"grid_key": "a\x00b"},
        {"grid_key": "a\nb"},
    ],
)
def test_malformed_trial_block_is_rejected_and_logged(
    bad: dict[str, object], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="taos.webactions"):
        paths, _ = _job(_result(**bad))

    assert _rows(paths) == []
    assert any("trial" in r.getMessage() for r in caplog.records)


def _without(key: str) -> dict[str, object]:
    return {k: v for k, v in _result().items() if k != key}


@pytest.mark.parametrize(
    "result",
    [{**_result(), "strategy": "someone-else"}, _without("trial"), {**_result(), "from": 3},
     {**_result(), "trial": "nope"}, ["not", "a", "dict"],
     {**_result(), "from": "2026-08-01T00:00:00+00:00\ud800"},
     # review M1: periode <= 64 karakter (dua waktu ISO sah dengan offset detik+mikrodetik)
     {**_result(), "from": "2026-08-01T00:00:00.123456+05:30:15.123456",
      "to": "2026-09-01T00:00:00.123456+05:30:15.123456"}],
)  # fmt: skip
def test_other_strategy_or_missing_block_is_rejected(
    result: object, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="taos.webactions"):
        paths, _ = _job(result)

    assert _rows(paths) == []


def test_summary_exposes_significance() -> None:
    found = summary(_result())

    assert found["trades"] == "3"
    assert found["significance_status"] == "random_like"
    assert found["p_adjusted"] == "0.4"
    assert "significance_status" not in summary({"metrics": {"trades": 1}})


def _job_row(paths: ProfilePaths) -> tuple[str, dict[str, object]]:
    with closing(db.open_database(paths.state_db, "state")) as conn:
        status, text = conn.execute("SELECT status, summary FROM backtest_jobs").fetchone()
    return str(status), json.loads(str(text))


def test_unexpected_recording_error_never_kills_the_job(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Review M1: kegagalan apa pun saat mencatat percobaan hanya peringatan; job tetap `done`."""

    def broken(*_a: object, **_kw: object) -> NoReturn:
        raise UnicodeEncodeError("utf-8", "\ud800", 0, 1, "surrogates not allowed")

    monkeypatch.setattr(backtest_trials, "record_trial", broken)
    with caplog.at_level(logging.WARNING, logger="taos.webactions"):
        paths, _ = _job(_result())

    status, found = _job_row(paths)
    assert status == "done"
    assert found["trial_recorded"] is False
    assert _rows(paths) == []
    assert any("not recorded" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(("trial", "recorded"), [({}, True), ({"spec_sha": "xyz"}, False)])
def test_summary_says_whether_the_trial_was_recorded(
    trial: dict[str, object], recorded: bool
) -> None:
    """Review L2: job web yang percobaannya tidak tercatat terlihat di ringkasannya."""
    paths, _ = _job(_result(**trial))

    status, found = _job_row(paths)
    assert status == "done"
    assert found["trial_recorded"] is recorded
    assert found["significance_status"] == "random_like"


def test_summary_counts_signals_rejected_by_the_risk_engine() -> None:
    """Pi 13 Nov: 16 sinyal, 16 ditolak, 0 trade tampak seperti 'strategi tidak memicu'."""
    run = {"metrics": {"trades": 0}, "signals": 16, "rejections": [{"reason": "R2"}] * 16}

    found = summary(run)

    assert (found["signals"], found["rejected"]) == ("16", "16")
    assert "signals" not in summary({"metrics": {"trades": 0}, "signals": True, "rejections": []})


def test_summary_exposes_overfit_numbers() -> None:
    result = {**_result(), "overfit": {"trades": 45, "dsr": {"probability": "0.9712"},
                                       "monte_carlo": {"drawdown_p95_pct": "12.50",
                                                       "prob_loss_pct": "3.10"}}}  # fmt: skip
    found = summary(result)
    assert found["dsr_probability"] == "0.9712"
    assert found["mc_p95_drawdown_pct"] == "12.50"
    assert found["mc_prob_loss_pct"] == "3.10"
    assert found["overfit_trades"] == "45"
    assert "dsr_probability" not in summary(_result())
