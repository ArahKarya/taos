"""Review U4/U5 M2: delay pelonggaran 30 menit tidak bisa diperpendek lewat demosi ke shadow.

Repro review: demote live_micro -> shadow (berkas langsung `mode: shadow`), settings-apply
pelonggaran langsung tertulis, restart, promote (cool-off 15 menit), commit. Perbaikan: delay
berlaku bila mode BERKAS atau mode BERJALAN adalah live/live_micro, atau ada stage promosi ke
sana; gerbang `no_recent_loosening` (24 jam) untuk promosi ke live_micro/live; demosi tidak
membatalkan atau mempercepat pelonggaran tertunda.
"""

import sqlite3
from contextlib import closing
from typing import Any

from taos.promotion.view import COOL_OFF_S
from taos.settings.files import file_hash
from taos.settings.yamltext import mode_text
from tests.integration.dashboard.u5_env import PAPER, PROFILE, SHADOW, Rig, key, rig
from tests.integration.dashboard.u5_env import promote_body as body

LIVE_MICRO = mode_text(SHADOW, "live_micro")


def _apply(r: Rig, n: int, path: str, value: object) -> dict[str, Any]:
    base = file_hash(r.paths.config.read_bytes())
    reply = r.post("settings-apply", {"idempotency_key": key(n), "confirm": PROFILE,
                                      "base_hash": base,
                                      "changes": [{"path": path, "value": value}]})  # fmt: skip
    return reply.json()["data"]


def _demote(r: Rig, n: int) -> dict[str, Any]:
    reply = r.post("demote", {"idempotency_key": key(n), "target": "shadow", "confirm": PROFILE})
    return reply.json()["data"]


def _staged(r: Rig) -> list[tuple[str, str, str]]:
    with closing(sqlite3.connect(r.paths.state_db)) as conn:
        sql = "SELECT id, status, due_at FROM settings_staged ORDER BY rowid"
        return conn.execute(sql).fetchall()


def _gate(data: dict[str, Any]) -> dict[str, Any]:
    items: list[dict[str, Any]] = data["checklist"]
    [found] = [i for i in items if i["id"] == "no_recent_loosening"]
    return found


def test_demote_then_loosen_is_still_delayed_while_live_micro_runs() -> None:
    with rig(config=LIVE_MICRO, running=LIVE_MICRO) as r:
        assert _demote(r, 1)["result_code"] == "demoted"
        assert r.mode() == "shadow"  # berkas sudah shadow, daemon masih live_micro

        loosen = (("risk.max_order_pct", "5"), ("risk.max_leverage", "4"),
                  ("risk.require_stop_loss", False))  # fmt: skip
        for n, (path, value) in enumerate(loosen, start=2):
            data = _apply(r, n, path, value)
            assert data["result_code"] == "staged", (path, data)


def test_a_loosening_is_delayed_while_a_promotion_from_shadow_is_staged() -> None:
    with rig() as r:  # shadow berjalan, shadow di berkas
        r.post("promote", body(1))
        data = _apply(r, 2, "risk.max_order_pct", "5")
        assert data["result_code"] == "staged"


def test_a_recent_loosening_blocks_promotion_to_live_micro() -> None:
    with rig() as r:
        assert _apply(r, 1, "risk.max_order_pct", "5")["result_code"] == "applied"  # shadow
        data = r.promotion(paper=PAPER)
        gate = _gate(data)
        refused = r.post("promote", body(2)).json()

    assert gate["status"] == "fail"
    assert gate["label"] == "no risk loosening applied or staged in the last 24 h"
    assert (gate["value"], gate["threshold"]) == ("1", "0 in 24 h")
    assert data["next"]["ready"] is False
    assert refused["error"]["result_code"] == "recent_loosening"


def test_a_tightening_does_not_block_promotion() -> None:
    with rig() as r:
        assert _apply(r, 1, "risk.max_order_pct", "1")["result_code"] == "applied"
        assert _gate(r.promotion(paper=PAPER))["status"] == "pass"


def test_a_loosening_staged_during_the_cool_off_blocks_the_commit() -> None:
    with rig() as r:
        stage = r.post("promote", body(1)).json()["data"]["result"]["stage_id"]
        assert _apply(r, 2, "risk.max_order_pct", "5")["result_code"] == "staged"
        r.advance(COOL_OFF_S)
        body3 = {"idempotency_key": key(3), "confirm": PROFILE, "confirm_mode": "live_micro",
                 "stage_id": stage}  # fmt: skip
        commit = r.post("promote-commit", body3)
        assert commit.json()["error"]["result_code"] == "recent_loosening"
        assert r.mode() == "shadow"


def test_demote_keeps_pending_loosenings_and_says_so() -> None:
    with rig(config=LIVE_MICRO, running=LIVE_MICRO) as r:
        assert _apply(r, 1, "risk.max_order_pct", "5")["result_code"] == "staged"
        before = _staged(r)

        data = _demote(r, 2)

        assert data["result_code"] == "demoted"
        assert _staged(r) == before  # tidak dibatalkan, jatuh tempo tidak dimajukan
        assert data["result"]["pending_settings"] == [before[0][0]]
        assert "keep their due time" in data["result"]["warning"]


def _delay(r: Rig) -> tuple[bool, str | None, str | None]:
    reply = r.get("settings")
    assert reply.status_code == 200, reply.text
    found = reply.json()["data"]
    return found["delay_applies"], found["delay_reason"], found["running"]["mode"]


def test_get_settings_reports_the_same_delay_rule_as_settings_apply() -> None:
    """`delay_applies`/`delay_reason` = aturan daemon M2 (bukan hanya mode berkas)."""
    with rig() as r:
        assert _delay(r) == (False, None, "shadow")
        r.post("promote", body(1))
        assert _delay(r) == (True, "promotion_stage_open", "shadow")
    with rig(config=LIVE_MICRO, running=LIVE_MICRO) as r:
        assert _delay(r) == (True, "file_mode_live", "live_micro")
        _demote(r, 1)
        assert _delay(r) == (True, "running_mode_live", "live_micro")
        assert _apply(r, 2, "risk.max_order_pct", "5")["result_code"] == "staged"
