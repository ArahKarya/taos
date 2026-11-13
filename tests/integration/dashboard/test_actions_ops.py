"""U3 (B60): aksi web satu per satu lewat rig daemon + dashboard sungguhan."""

import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest

from taos import operator
from taos.journal import db
from taos.memory.store import MemoryStore, proposal_check
from taos.oms.loss_limits import enforce_loss_limits
from taos.risk.killswitch import KillSwitchStore
from taos.rpc.server import ui_socket_path
from taos.runtime import profile_lock
from tests.integration.dashboard.actions_env import LOGIN, PROFILE, Rig, key, rig


@pytest.fixture
def r() -> Iterator[Rig]:
    with rig() as built:
        yield built


def _data(response: httpx.Response) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _refused(response: httpx.Response) -> str:
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "refused"
    return str(error["result_code"])


# --- kill / panic / resume ---------------------------------------------------------------


def test_panic_closes_through_the_daemon_path(r: Rig) -> None:
    data = _data(r.post("panic", {"idempotency_key": key(), "confirm": PROFILE, "venue": "paper"}))

    assert data["result_code"] == "panic_on"
    assert data["result"] == {"scope": "venue", "venue": "paper", "cancelled": 0, "closed": 0,
                              "remaining_positions": 0}  # fmt: skip
    assert r.runtime.oms.killswitch.state().venues == {"paper": "panic"}


def test_unknown_venue_is_refused(r: Rig) -> None:
    body = {"idempotency_key": key(), "confirm": PROFILE, "venue": "binance"}

    assert _refused(r.post("kill", body)) == "unknown_venue"
    assert r.runtime.oms.killswitch.state().global_mode is None


def _trip_r15(conn: sqlite3.Connection) -> KillSwitchStore:
    store = KillSwitchStore(conn)
    store.activate(mode="kill", trigger="R15", actor="risk")
    return store


def test_loss_limit_resume_follows_the_cli_rule_exactly(r: Rig) -> None:
    """Web dan CLI memakai `resume_in` yang sama: R15 boleh di-resume oleh operator, lalu tidak
    dipasang ulang otomatis sampai 00:00 WIB. Dibandingkan langsung dengan jalur CLI."""
    oms = r.runtime.oms
    with oms.lock:
        _trip_r15(oms.journal.connection)
    body = {"idempotency_key": key(), "confirm": PROFILE, "reason": "checked, market calm"}

    data = _data(r.post("resume", body))

    assert data["result_code"] == "resumed"
    assert data["result"]["loss_limit_trip"] is True
    assert data["result"]["still_active"] == {"global": None, "venues": {}}
    web_events = _events(oms.journal.connection)
    # CLI pada journal kembar: kejadian yang sama, hanya actor yang berbeda.
    with closing(db.connect(r.paths.root / "twin.db")) as twin:
        db.migrate(twin, "trades")
        operator.resume_in(_trip_r15(twin), None, actor=operator.OPERATOR_ACTOR)
        cli_events = _events(twin)
    assert [e[:3] for e in web_events] == [e[:3] for e in cli_events]
    assert web_events[-1][3] == f"operator:web:{LOGIN}"
    # Aturan cool-down CLI berlaku sama: R15 tidak memasang kill lagi hari ini.
    now = datetime.now(UTC)
    with oms.lock:
        oms.journal.record_pnl(PROFILE, Decimal(1000), Decimal(0))
        tripped = enforce_loss_limits(oms.journal, oms.killswitch, r.runtime.config.risk, now,
                                      Decimal(1), actor="risk")  # fmt: skip
    assert tripped is None
    assert oms.killswitch.state().global_mode is None


def _events(conn: sqlite3.Connection) -> list[tuple[str, str, str, str]]:
    rows = conn.execute(
        "SELECT scope, mode, action, actor FROM kill_switch_events ORDER BY rowid"
    ).fetchall()
    return [(str(a), str(b), str(c), str(d)) for a, b, c, d in rows]


def test_sabotage_non_operator_actor_could_not_resume(r: Rig) -> None:
    """Actor web wajib berawalan `operator`: tanpa itu kill switch menolak dimatikan."""
    with r.runtime.oms.lock:
        store = _trip_r15(r.runtime.oms.journal.connection)
        with pytest.raises(PermissionError):
            store.deactivate(actor=f"web:{LOGIN}")


def test_resume_without_kill_is_a_noop(r: Rig) -> None:
    body = {"idempotency_key": key(), "confirm": PROFILE, "reason": "test"}

    assert _data(r.post("resume", body))["result_code"] == "nothing_to_resume"


# --- strategi -----------------------------------------------------------------------------


def _status(r: Rig) -> str:
    text = (r.paths.skills / "ema-trend" / "SKILL.md").read_text(encoding="utf-8")
    return next(line for line in text.splitlines() if line.startswith("status:"))


def test_pause_and_unpause(r: Rig) -> None:
    paused = _data(r.post("strategy-pause", {"idempotency_key": key(1), "strategy": "ema-trend"}))
    body = {"idempotency_key": key(2), "strategy": "ema-trend", "confirm": PROFILE}
    unpaused = _data(r.post("strategy-unpause", body))

    sha = paused["result"].pop("sha256")
    assert paused["result"] == {"strategy": "ema-trend", "status_before": "active",
                                "status_after": "watch"}  # fmt: skip
    assert len(sha) == 64
    assert unpaused["result_code"] == "unpaused"
    assert _status(r) == "status: active"


def test_unpause_only_reverts_a_web_pause(r: Rig) -> None:
    path = r.paths.skills / "ema-trend" / "SKILL.md"
    path.write_text(path.read_text().replace("status: active", "status: watch"), encoding="utf-8")
    body = {"idempotency_key": key(), "strategy": "ema-trend", "confirm": PROFILE}

    assert _refused(r.post("strategy-unpause", body)) == "not_paused"
    assert _status(r) == "status: watch"


def test_unpause_refused_when_file_changed_after_the_pause(r: Rig) -> None:
    """Review L5: un-pause hanya membalik file yang SAMA dengan yang di-pause web (sha256)."""
    paused = _data(r.post("strategy-pause", {"idempotency_key": key(1), "strategy": "ema-trend"}))
    path = r.paths.skills / "ema-trend" / "SKILL.md"
    path.write_text(path.read_text() + "\nEdited by hand.\n", encoding="utf-8")
    body = {"idempotency_key": key(2), "strategy": "ema-trend", "confirm": PROFILE}

    assert len(str(paused["result"]["sha256"])) == 64
    assert _refused(r.post("strategy-unpause", body)) == "file_changed"
    assert _status(r) == "status: watch"


def test_pause_of_draft_or_unknown_is_refused(r: Rig) -> None:
    draft = r.post("strategy-pause", {"idempotency_key": key(1), "strategy": "ema-trend-4h"})
    unknown = r.post("strategy-pause", {"idempotency_key": key(2), "strategy": "nope"})

    assert _refused(draft) == "not_active"
    assert _refused(unknown) == "unknown_strategy"


# --- pipeline, memori ---------------------------------------------------------------------


def test_pipeline_run_and_dedupe(r: Rig) -> None:
    first = _data(r.post("pipeline-run", {"idempotency_key": key(1), "pipeline": "majors"}))
    second = r.post("pipeline-run", {"idempotency_key": key(2), "pipeline": "majors"})
    unknown = r.post("pipeline-run", {"idempotency_key": key(3), "pipeline": "other"})

    assert first["status"] == "accepted"
    run = r.get(f"pipeline/runs/{first['result']['run_id']}").json()["data"]
    assert run["trigger_kind"] == "web"
    assert _refused(second) == "pipeline_running"
    assert _refused(unknown) == "unknown_pipeline"
    audit = r.get("audit", kind="pipeline_run").json()["data"]
    assert audit[0]["actor"] == "web"


def test_memory_accept_needs_the_content_check(r: Rig) -> None:
    store = MemoryStore.open(r.paths.state_db)
    try:
        accepted = store.propose_profile("Operator trades BTC only on weekdays.")
        rejected = store.propose_profile("Operator likes memecoins.")
    finally:
        store.close()
    listed = r.get("agent/memory/proposals").json()["data"]
    check = next(p["check"] for p in listed if p["id"] == accepted)
    assert check == proposal_check("Operator trades BTC only on weekdays.")

    wrong = r.post("memory-accept", {"idempotency_key": key(1), "proposal_id": accepted,
                                     "check": "000000"})  # fmt: skip
    ok = r.post("memory-accept", {"idempotency_key": key(2), "proposal_id": accepted,
                                  "check": check})  # fmt: skip
    no = r.post("memory-reject", {"idempotency_key": key(3), "proposal_id": rejected})
    again = r.post("memory-reject", {"idempotency_key": key(4), "proposal_id": rejected})

    assert _refused(wrong) == "check_mismatch"
    assert _data(ok)["result_code"] == "accepted"
    assert _data(no)["result_code"] == "rejected"
    assert _refused(again) == "proposal_not_pending"


# --- backtest -----------------------------------------------------------------------------

BT = {"strategy": "ema-trend", "mode": "run", "from": "2026-08-01", "to": "2026-09-01"}


def _wait_job(r: Rig, job_id: str, status: str) -> dict[str, Any]:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        job = _data(r.get(f"backtests/{job_id}"))
        if job["status"] == status:
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} never reached {status}")


def _child(r: Rig, index: int) -> Any:
    deadline = time.monotonic() + 10
    while len(r.spawner.children) <= index and time.monotonic() < deadline:
        time.sleep(0.02)
    return r.spawner.children[index]


def test_backtest_runs_one_at_a_time_and_persists(r: Rig) -> None:
    first = _data(r.post("backtest", {"idempotency_key": key(1), **BT}))
    job = first["result"]["job_id"]
    _wait_job(r, job, "running")
    second = r.post("backtest", {"idempotency_key": key(2), **BT})

    assert _refused(second) == "job_running"
    _child(r, 0).release.set()
    done = _wait_job(r, job, "done")
    # Review L2: hasil anak tanpa blok `trial` -> percobaan tidak tercatat, dan itu terlihat.
    assert done["summary"] == {"net_return_pct": "1.5", "trades": "3", "trial_recorded": "false"}
    assert done["result"]["metrics"]["trades"] == 3
    assert r.spawner.argv[0][3:7] == ["backtest", "run", "ema-trend", "--profile"]
    detail = _data(r.get("strategies/ema-trend"))
    assert detail["backtests"]["recent"][0]["id"] == job
    third = _data(r.post("backtest", {"idempotency_key": key(3), **BT}))
    assert third["status"] == "accepted"  # slot bebas lagi
    _child(r, 1).release.set()


def test_backtest_cancel(r: Rig) -> None:
    job = _data(r.post("backtest", {"idempotency_key": key(1), **BT}))["result"]["job_id"]
    _wait_job(r, job, "running")

    cancelled = _data(r.post("backtest-cancel", {"idempotency_key": key(2), "job_id": job}))
    child = _child(r, 0)
    child.code = -15  # proses palsu mati oleh SIGTERM
    child.release.set()

    assert cancelled["result_code"] == "cancelled"
    assert _wait_job(r, job, "cancelled")["status"] == "cancelled"


def test_sweep_is_cli_only(r: Rig) -> None:
    response = r.post("backtest", {"idempotency_key": key(), **BT, "mode": "sweep"})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "mode_not_allowed"


# --- chat ---------------------------------------------------------------------------------


def test_chat_uses_the_operator_desk_and_records_identity(r: Rig) -> None:
    turn = _data(r.post("chat", {"idempotency_key": key(1), "text": "ping"}))["result"]["turn_id"]

    found = _data(r.get(f"chat/turns/{turn}", wait="10"))
    history: list[dict[str, Any]] = r.get("chat/turns").json()["data"]

    assert found["status"] == "done"
    assert found["reply"].startswith("pong")
    assert (found["login"], found["prompt"]) == (LOGIN, "ping")
    assert found["session_id"]
    assert history[0]["id"] == turn


def test_chat_unavailable_without_desk() -> None:
    with rig(with_desk=False) as built:
        response = built.post("chat", {"idempotency_key": key(), "text": "ping"})
        assert _refused(response) == "chat_unavailable"


# --- daemon lama --------------------------------------------------------------------------


def test_old_daemon_without_ui_socket_is_read_only(r: Rig) -> None:
    ui_socket_path(r.paths).unlink()  # daemon pra-U3: hanya rpc.sock
    with profile_lock(r.paths):
        response = r.post("kill", {"idempotency_key": key(), "confirm": PROFILE})
        caps = _data(r.get("actions"))

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "daemon_no_ui_socket"
    assert caps["available"] is False
    assert caps["reason"] in {"daemon_no_ui_socket", "daemon_down"}
