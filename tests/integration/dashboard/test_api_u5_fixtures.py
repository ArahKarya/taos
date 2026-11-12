"""U5: jawaban handler sungguhan berbentuk sama dengan `tests/fixtures/ui_api/u5/*.json`."""

import json
from pathlib import Path

import httpx

from taos.promotion.view import COOL_OFF_S
from tests.integration.dashboard.test_api import _floats, _shape
from tests.integration.dashboard.test_api_u3_fixtures import _strip
from tests.integration.dashboard.u5_env import PAPER, PROFILE, key, rig
from tests.integration.dashboard.u5_env import promote_body as body

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "ui_api" / "u5"


def _check(name: str, response: httpx.Response) -> None:
    fixture = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    payload = response.json()
    assert _shape(_strip(fixture), _strip(payload)) == [], (name, payload)
    assert _floats(payload) == [], name


def test_every_u5_fixture_matches_the_real_handlers() -> None:
    with rig() as r:
        _check("error_not_ready", r.post("promote", body(1, paper_profile=None)))
        staged = r.post("promote", body(2))
        _check("action_promote", staged)
        stage = staged.json()["data"]["result"]["stage_id"]
        _check("promotion", r.get("promotion", paper=PAPER))
        commit = {"confirm": PROFILE, "confirm_mode": "live_micro", "stage_id": stage}
        _check("error_cool_off", r.post("promote-commit", {"idempotency_key": key(3), **commit}))
        cancel = {"idempotency_key": key(4), "stage_id": stage}
        _check("action_promote_cancel", r.post("promote-cancel", cancel))
        stage = r.post("promote", body(5)).json()["data"]["result"]["stage_id"]
        r.advance(COOL_OFF_S)
        commit = {**commit, "stage_id": stage}
        _check("action_promote_commit",
               r.post("promote-commit", {"idempotency_key": key(6), **commit}))  # fmt: skip
        _check("action_demote", r.post("demote", {"idempotency_key": key(7), "target": "shadow",
                                                  "confirm": PROFILE}))  # fmt: skip
        _check("promotion_history", r.get("promotion/history"))
        _check("audit_promotion", r.get("audit", kind="promotion"))
        r.paths.root.joinpath("rpc-ui.sock").unlink()
        from taos.dashboard import api_u5  # noqa: PLC0415

        api_u5._cache.clear()  # pyright: ignore[reportPrivateUsage]
        _check("promotion_unavailable", r.get("promotion"))
