"""Monitor Live: `GET activity` + `/stream?activity=<p>` lewat dashboard + daemon sungguhan.

Jawaban berbentuk sama dengan `tests/fixtures/ui_api/monitor/activity.json` (salinan identik di
`web/mock/fixtures/monitor/`). Bukti utama: teks prompt/jawaban LLM, alasan, dan teks riset yang
ditanam tidak pernah sampai ke browser, baik lewat GET maupun SSE.
"""

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from taos.llm.client import LlmClient, Route
from taos.llm.types import Message
from taos.obs import activity
from tests.integration.dashboard.actions_env import PROFILE, Rig, key, rig
from tests.integration.dashboard.test_actions_ops import BT, _data, _wait_job
from tests.integration.dashboard.test_api import _floats, _shape
from tests.unit.llm.test_client import FakeTransport, _response

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "ui_api" / "monitor"
PLANTED = "PLANTED-PROMPT-7f3a"
DYNAMIC = {"attrs"}


def _strip(value: Any) -> Any:
    if isinstance(value, dict):
        items: dict[str, Any] = value
        return {k: ({} if k in DYNAMIC else _strip(v)) for k, v in items.items()}
    if isinstance(value, list):
        return [_strip(v) for v in value]  # pyright: ignore[reportUnknownVariableType]
    return value


def _llm_call() -> None:
    """Panggilan LLM sungguhan (transport palsu) dengan prompt dan jawaban berisi penanda."""
    client = LlmClient(primary=Route("openai_compat", FakeTransport(_response(f"ok {PLANTED}")),
                                     "cc/claude-sonnet-5-5"))  # fmt: skip
    with activity.task("autopilot"):
        client.complete(system=f"system {PLANTED}", messages=(Message("user", PLANTED * 50),))


def _seed() -> int:
    _llm_call()
    activity.point("strategy", "ema-trend", "no_signal", symbol="BTC/USDT", timeframe="4h")
    activity.point("risk", "R18", "rejected", symbol="BTC/USDT", side="buy", qty="0.00008")
    activity.point("research", f"web {PLANTED}", "ok")  # teks bebas sebagai nama: ditolak
    activity.point("research", "web.search", PLANTED, error=f"{PLANTED} failed")
    return activity.start("backtest", "ema-trend", job="bt-0123456789abcdef", mode="run",
                          limit_s=1200)  # fmt: skip


def _schedule(r: Rig) -> None:
    conn = sqlite3.connect(r.paths.state_db)
    with conn:
        conn.execute("INSERT INTO scheduler_jobs (name, schedule, next_run_at, updated_at)"
                     " VALUES ('autopilot', '5m [UTC]', '2026-11-14T09:35:00+00:00',"
                     " '2026-11-14T09:30:00+00:00')")  # fmt: skip
    conn.close()


def test_activity_matches_the_fixture_and_never_leaks_text() -> None:
    with rig() as r:
        _seed()
        _schedule(r)
        response = r.get("activity")
        body = response.json()

        assert response.status_code == 200, body
        fixture = json.loads((FIXTURES / "activity.json").read_text(encoding="utf-8"))
        assert _shape(_strip(fixture), _strip(body)) == []
        assert _floats(body) == []
        assert PLANTED not in response.text
        data = body["data"]
        assert data["daemon"] == {"available": True, "code": None}
        kinds = [e["kind"] for e in data["events"]]
        assert kinds == ["llm", "llm", "strategy", "risk", "research", "backtest"]
        llm_end = data["events"][1]
        assert llm_end["attrs"] == {"input_tokens": 1_000_000, "output_tokens": 0,
                                    "fallback": False}  # fmt: skip
        assert [x["kind"] for x in data["running"]] == ["backtest"]
        assert data["schedule"] == [
            {
                "name": "autopilot",
                "schedule": "5m [UTC]",
                "next_run_at": "2026-11-14T09:35:00Z",
                "last_status": None,
            }
        ]


def test_sabotage_without_the_name_check_text_would_leak(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bukti test di atas bermakna: tanpa penyaring nama, teks bebas sampai ke browser."""
    monkeypatch.setattr(activity, "code", lambda value: value if isinstance(value, str) else None)
    with rig() as r:
        activity.point("research", f"web {PLANTED}", "ok")
        assert PLANTED in r.get("activity").text


def test_cursor_returns_only_newer_events_and_detects_a_restart() -> None:
    with rig() as r:
        activity.point("data", "candles", "ok", count=1)
        first = r.get("activity").json()["data"]
        activity.point("data", "candles", "ok", count=2)
        later = r.get("activity", cursor=first["cursor"]).json()["data"]
        assert [e["attrs"]["count"] for e in later["events"]] == [2]
        assert later["reset"] is False

        activity.install(activity.Recorder())  # daemon "restart": boot baru
        activity.point("data", "candles", "ok", count=3)
        after = r.get("activity", cursor=later["cursor"]).json()["data"]
        assert after["reset"] is True
        assert [e["attrs"]["count"] for e in after["events"]] == [3]


@pytest.mark.parametrize("cursor", ["x", "e30", "W10"])
def test_bad_cursor_is_400(cursor: str) -> None:
    with rig() as r:
        response = r.get("activity", cursor=cursor)
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "bad_cursor"


def test_daemon_down_answers_200_with_a_code_and_the_schedule() -> None:
    with rig() as r:
        _schedule(r)
        (r.paths.root / "rpc-ui.sock").unlink()
        data = r.get("activity").json()["data"]
        assert data["daemon"]["available"] is False
        assert data["daemon"]["code"] in {"daemon_down", "no_ui_socket", "daemon_unavailable"}
        assert data["events"] == []
        assert [j["name"] for j in data["schedule"]] == ["autopilot"]


def _stream_until_activity(r: Rig, profile: str = PROFILE) -> tuple[int, str]:
    found = ""
    with httpx.stream("GET", f"{r.url}/api/v1/stream", params={"activity": profile},
                      timeout=15) as response:  # fmt: skip
        if response.status_code != 200:
            return response.status_code, response.read().decode()
        for chunk in response.iter_text():
            found += chunk
            if "event: activity" in found and found.rstrip().endswith("}"):
                break
    return 200, found


def test_stream_sends_activity_events_without_text() -> None:
    with rig() as r:
        _seed()
        status, raw = _stream_until_activity(r)
        assert status == 200
        assert "event: activity" in raw
        assert PLANTED not in raw
        block = raw.split("event: activity\n", 1)[1].split("\n\n", 1)[0]
        payload = json.loads(block.removeprefix("data: "))
        assert payload["profile"] == PROFILE
        assert [e["kind"] for e in payload["events"]][:2] == ["llm", "llm"]


def test_stream_for_an_invisible_profile_is_404() -> None:
    with rig() as r:
        status, _body = _stream_until_activity(r, "other")
        assert status == 404


def test_backtest_job_is_a_running_card_until_it_finishes() -> None:
    with rig() as r:
        job = _data(r.post("backtest", {"idempotency_key": key(1), **BT}))["result"]["job_id"]
        deadline = time.monotonic() + 10
        while not r.get("activity").json()["data"]["running"] and time.monotonic() < deadline:
            time.sleep(0.05)
        [card] = r.get("activity").json()["data"]["running"]
        assert (card["kind"], card["name"]) == ("backtest", "ema-trend")
        assert card["attrs"] == {"job": job, "mode": "run", "limit_s": 1200}

        r.spawner.children[0].release.set()
        _wait_job(r, job, "done")
        deadline = time.monotonic() + 10
        data = r.get("activity").json()["data"]
        while data["running"] and time.monotonic() < deadline:  # span ditutup sesudah UPDATE
            time.sleep(0.05)
            data = r.get("activity").json()["data"]
        assert data["running"] == []
        assert (data["events"][-1]["phase"], data["events"][-1]["status"]) == ("end", "done")
