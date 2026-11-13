"""A1 §5 (B66): `GET autopilot` + aksi `autopilot-off` lewat dashboard + daemon sungguhan.

Jawaban berbentuk sama dengan `tests/fixtures/ui_api/a1/*.json` (kunci dan tipe JSON; `params` dan
`result` berkunci dinamis); frontend membangun mock dari fixture ini.
"""

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

import httpx

from taos.autopilot.store import AutopilotStore, Decision, sync_state
from tests.integration.dashboard.actions_env import PROFILE, Rig, key, rig
from tests.integration.dashboard.test_api import _floats, _shape

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "ui_api" / "a1"
DYNAMIC = {"result", "params"}


def _strip(value: Any) -> Any:
    if isinstance(value, dict):
        items: dict[str, Any] = value
        return {k: ({} if k in DYNAMIC else _strip(v)) for k, v in items.items()}
    if isinstance(value, list):
        return [_strip(v) for v in value]  # pyright: ignore[reportUnknownVariableType]
    return value


def _check(name: str, response: httpx.Response) -> None:
    fixture = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    body = response.json()
    assert response.status_code == 200, body
    assert _shape(_strip(fixture), _strip(body)) == [], (name, body)
    assert _floats(body) == [], name


def _seed(r: Rig) -> AutopilotStore:
    store = AutopilotStore(r.paths.state_db, r.paths.name)
    sync_state(store, True)
    store.record(Decision("ap-20261113T0600-3fa9c1", "tune", "applied", "ema-trend",
                          {"signals.0.fast": 15}, "faster entries",
                          "strategy-activate: activated", "m", "a" * 64))  # fmt: skip
    store.record(Decision("ap-20261113T0600-3fa9c1", "skip", "skipped",
                          detail="pending_fees: 1 transaction fee(s) unbooked"))  # fmt: skip
    store.record(Decision("ap-20261113T0600-3fa9c1", "restart", "applied",
                          reason="apply tune ema-trend applied",
                          detail="daemon-restart: restarting"))  # fmt: skip
    return store


def test_autopilot_read_and_off_match_the_fixtures() -> None:
    with rig() as r:
        store = _seed(r)
        _check("autopilot", r.get("autopilot"))

        off = r.post("autopilot-off", {"idempotency_key": key(1), "confirm": PROFILE})
        _check("autopilot_off", off)

        state = store.state()
        assert state is not None
        assert state.state == "off"
        after = r.get("autopilot").json()["data"]
        assert after["state"] == "off"
        assert after["next_cycle_at"] is None
        assert after["decisions"][0]["action"] == "off"


def test_autopilot_off_needs_the_typed_profile_name() -> None:
    with rig() as r:
        store = _seed(r)

        refused = r.post("autopilot-off", {"idempotency_key": key(1)})

        assert refused.status_code == 400
        assert refused.json()["error"]["code"] == "confirm_mismatch"
        state = store.state()
        assert state is not None
        assert state.state == "on"


def test_autopilot_off_is_audited_like_other_web_actions() -> None:
    with rig() as r:
        _seed(r)
        r.post("autopilot-off", {"idempotency_key": key(1), "confirm": PROFILE})

        with sqlite3.connect(r.paths.state_db) as conn:
            row = conn.execute("SELECT action, login, source, status, result_code FROM ui_actions"
                               " WHERE action = 'autopilot-off'").fetchone()  # fmt: skip
        assert row == ("autopilot-off", "alice@example.com", "web", "done", "turned_off")


def test_autopilot_read_works_before_the_first_run() -> None:
    with rig() as r:
        data = r.get("autopilot").json()["data"]

    assert data["state"] == "off"
    assert data["decisions"] == []
    assert data["quota"]["actions_max"] == 5


def test_the_restart_system_row_is_in_the_fixture_and_the_read() -> None:
    fixture = json.loads((FIXTURES / "autopilot.json").read_text(encoding="utf-8"))
    actions = {d["action"] for d in fixture["data"]["decisions"]}
    assert {"restart", "skip"} <= actions
    with rig() as r:
        _seed(r)
        decisions = r.get("autopilot").json()["data"]["decisions"]
    restart = next(d for d in decisions if d["action"] == "restart")
    assert (restart["verdict"], restart["strategy"], restart["params"]) == ("applied", None, None)


def test_settings_autopilot_fixture_is_the_real_field_table() -> None:
    """Kontrak setelan web: grup `autopilot` dari handler `/settings` sungguhan (config bawaan).

    `TAOS_WRITE_FIXTURES=1` menulis ulang fixture; salinannya di `web/mock/fixtures/a1/`.
    """
    with rig() as r:
        sections = r.get("settings").json()["data"]["sections"]
    group = next(s for s in sections if s["key"] == "autopilot")
    path = FIXTURES / "settings_autopilot.json"
    if os.environ.get("TAOS_WRITE_FIXTURES") == "1":
        path.write_text(json.dumps(group, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    assert json.loads(path.read_text(encoding="utf-8")) == group
