"""U3: jawaban handler sungguhan berbentuk sama dengan `tests/fixtures/ui_api/u3/*.json`
(kunci dan tipe JSON; `null` cocok dengan tipe apa pun; `result`, `params`, `fields`, `summary`
berkunci dinamis). Frontend membangun mock dari fixture ini."""

import json
import time
from pathlib import Path
from typing import Any

import httpx

from taos.memory.store import MemoryStore
from tests.integration.dashboard.actions_env import PROFILE, Rig, key, rig
from tests.integration.dashboard.test_api import _floats, _shape

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "ui_api" / "u3"
DYNAMIC = {"result", "params", "fields", "summary"}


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
    assert _shape(_strip(fixture), _strip(body)) == [], name
    assert _floats(body) == [], name


def _wait(r: Rig, path: str, field: str, value: str) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if r.get(path).json()["data"][field] == value:
            return
        time.sleep(0.05)
    raise AssertionError(path)


def _wait_child(r: Rig) -> None:
    deadline = time.monotonic() + 10
    while not r.spawner.children and time.monotonic() < deadline:
        time.sleep(0.02)


def test_every_u3_fixture_matches_the_real_handlers() -> None:
    with rig() as r:
        _check("session", httpx.get(f"{r.url}/api/v1/session"))
        _check("actions", r.get("actions"))
        confirm = {"confirm": PROFILE}
        _check(
            "action_strategy_pause",
            r.post("strategy-pause", {"idempotency_key": key(1), "strategy": "ema-trend"}),
        )
        _check(
            "action_strategy_unpause",
            r.post(
                "strategy-unpause", {"idempotency_key": key(2), "strategy": "ema-trend", **confirm}
            ),
        )
        _check(
            "action_pipeline_run",
            r.post("pipeline-run", {"idempotency_key": key(3), "pipeline": "majors"}),
        )
        bt = {"strategy": "ema-trend", "mode": "run", "from": "2026-08-01", "to": "2026-09-01"}
        started = r.post("backtest", {"idempotency_key": key(4), **bt})
        _check("action_backtest", started)
        job = started.json()["data"]["result"]["job_id"]
        _wait_child(r)
        r.spawner.children[0].release.set()
        _wait(r, f"backtests/{job}", "status", "done")
        _check("backtests", r.get("backtests"))
        _check("backtest", r.get(f"backtests/{job}"))
        _check(
            "action_backtest_cancel",
            r.post("backtest-cancel", {"idempotency_key": key(5), "job_id": job}),
        )
        store = MemoryStore.open(r.paths.state_db)
        try:
            first = store.propose_profile("Operator prefers BTC.")
            second = store.propose_profile("Operator prefers ETH.")
        finally:
            store.close()
        proposals = r.get("agent/memory/proposals")
        _check("memory_proposals", proposals)
        check = proposals.json()["data"][0]["check"]
        _check(
            "action_memory_accept",
            r.post(
                "memory-accept", {"idempotency_key": key(6), "proposal_id": first, "check": check}
            ),
        )
        _check(
            "action_memory_reject",
            r.post("memory-reject", {"idempotency_key": key(7), "proposal_id": second}),
        )
        chat = r.post("chat", {"idempotency_key": key(8), "text": "ping"})
        _check("action_chat", chat)
        turn = chat.json()["data"]["result"]["turn_id"]
        _check("chat_turn", r.get(f"chat/turns/{turn}", wait="10"))
        _check("chat_turns", r.get("chat/turns"))
        _check("action_chat_new", r.post("chat-new", {"idempotency_key": key(9)}))
        _check("action_kill", r.post("kill", {"idempotency_key": key(10), **confirm}))
        _check(
            "action_resume",
            r.post("resume", {"idempotency_key": key(11), "reason": "checked", **confirm}),
        )
        _check(
            "action_panic",
            r.post("panic", {"idempotency_key": key(12), "venue": "paper", **confirm}),
        )
        _check("audit_web_action", r.get("audit", kind="web_action"))
        _check(
            "error_refused",
            r.post(
                "strategy-unpause", {"idempotency_key": key(13), "strategy": "ema-trend", **confirm}
            ),
        )
        _check("error_confirm_mismatch", r.post("kill", {"idempotency_key": key(14)}))
        _check(
            "error_missing_action_header",
            r.post("kill", {"idempotency_key": key(15), **confirm}, **{"X-TAOS-Action": ""}),
        )
        _check(
            "error_idempotency_conflict",
            r.post("kill", {"idempotency_key": key(10), "venue": "paper", **confirm}),
        )
        r.api.set("127.0.0.1", {"Node": {}, "UserProfile": {"LoginName": "eve@example.com"}})
        _check("error_not_operator", r.post("chat-new", {"idempotency_key": key(16)}))
