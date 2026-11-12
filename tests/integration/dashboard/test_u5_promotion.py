"""U5 (B63): promosi/demosi mode dari web lewat daemon; checklist = aturan CLI + gerbang web."""

import time
from contextlib import closing
from datetime import timedelta

import pytest

from taos.journal import db
from taos.promote import promote
from taos.promotion.config_write import BACKUP_DIR
from taos.promotion.view import COMMIT_WINDOW_S, COOL_OFF_S
from taos.settings import guard
from taos.settings.yamltext import mode_text
from taos.webactions.schema import SPECS
from tests.integration.dashboard.u5_env import NOW, PAPER, PROFILE, SHADOW, Rig, key, rig
from tests.integration.dashboard.u5_env import promote_body as body

LIVE_MICRO = mode_text(SHADOW, "live_micro")


def _ids(data: dict[str, object], status: str) -> set[str]:
    items: list[dict[str, str]] = data["checklist"]  # type: ignore[assignment]
    return {i["id"] for i in items if i["status"] == status}


def _stage(r: Rig, n: int = 1) -> str:
    staged = r.post("promote", body(n))
    assert staged.status_code == 200, staged.text
    data = staged.json()["data"]
    assert (data["status"], data["result_code"]) == ("accepted", "staged")
    return str(data["result"]["stage_id"])


def _commit(r: Rig, stage: str, n: int) -> object:
    return r.post("promote-commit", {"idempotency_key": key(n), "confirm": PROFILE,
                                     "confirm_mode": "live_micro", "stage_id": stage})  # fmt: skip


def test_ready_shadow_profile_shows_a_passing_checklist() -> None:
    with rig() as r:
        data = r.promotion(paper=PAPER)

    assert data["evaluated"] is True
    assert (data["current_mode"], data["running_mode"]) == ("shadow", "shadow")
    assert data["next"]["mode"] == "live_micro"
    assert data["next"]["ready"] is True, data["checklist"]
    assert data["next"]["delay_s"] == COOL_OFF_S
    assert {
        "days_in_shadow",
        "clean_reconciliation",
        "behaves_like_paper",
        "kill_switch_off",
        "reconciliation_healthy",
        "no_pending_tx_fees",
        "privilege_separation",
        "no_restart_pending",
        "target_config_valid",
        "doctor:secrets",
    } <= _ids(data, "pass")
    assert _ids(data, "fail") == _ids(data, "unknown") == set()


def test_live_promotion_is_staged_and_the_cool_off_cannot_be_bypassed() -> None:
    with rig() as r:
        stage = _stage(r)
        assert r.mode() == "shadow"  # stage tidak mengubah apa pun

        early = _commit(r, stage, 2)
        assert early.status_code == 409  # type: ignore[attr-defined]
        assert early.json()["error"]["result_code"] == "cool_off"  # type: ignore[attr-defined]
        r.advance(COOL_OFF_S - 1)
        assert _commit(r, stage, 3).json()["error"]["result_code"] == "cool_off"  # type: ignore[attr-defined]
        assert r.mode() == "shadow"

        r.advance(1)
        done = _commit(r, stage, 4)
        data = done.json()["data"]  # type: ignore[attr-defined]
        assert (data["status"], data["result_code"]) == ("done", "applied")
        assert data["result"]["restart_required"] is True
        assert r.mode() == "live_micro"
        text = r.paths.config.read_text(encoding="utf-8")
        assert "# mode sekarang" in text
        assert "# profil shadow untuk uji U5" in text
        backup = r.paths.root / BACKUP_DIR / str(data["result"]["backup"])
        assert backup.read_text(encoding="utf-8") == SHADOW
        assert backup.stat().st_mode & 0o777 == 0o600

        after = r.promotion(paper=PAPER)
        assert after["restart_required"] is True
        assert after["next"] is None
        assert after["demote"] == ["shadow"]
        assert r.events() == [("staged", "staged"), ("refused", "cool_off"),
                              ("refused", "cool_off"), ("applied", "applied")]  # fmt: skip


def test_a_web_promotion_uses_the_u4a_writer_guard_and_restart() -> None:
    """Konvergensi U4a x U5: mode ditulis penulis setelan U4a (penanda guard anti-brick), lalu
    UI memanggil `daemon-restart` U4a; `restart_pending` hilang setelah daemon start ulang."""
    with rig() as r:
        stage = _stage(r)
        r.advance(COOL_OFF_S)
        data = _commit(r, stage, 2).json()["data"]  # type: ignore[attr-defined]
        assert data["result_code"] == "applied"
        marker = r.paths.root / BACKUP_DIR / guard.MARKER
        assert str(data["result"]["backup"]) in marker.read_text(encoding="utf-8")
        assert r.promotion(paper=PAPER)["restart_required"] is True

        restart = r.post("daemon-restart", {"idempotency_key": key(3), "confirm": PROFILE})
        assert restart.status_code == 200, restart.text
        assert restart.json()["data"]["result_code"] == "restarting"
        deadline = time.monotonic() + 5
        while r.facts.restarts == 0 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert r.facts.restarts == 1

    # Daemon baru membaca config.yaml (live_micro): mode berkas = mode berjalan.
    with rig(LIVE_MICRO, running=LIVE_MICRO) as r:
        after = r.promotion()
        assert after["restart_required"] is False
        assert (after["current_mode"], after["running_mode"]) == ("live_micro", "live_micro")


def test_a_stage_expires_after_the_commit_window() -> None:
    with rig() as r:
        stage = _stage(r)
        r.clock.advance(COOL_OFF_S + COMMIT_WINDOW_S)
        late = _commit(r, stage, 2)

        assert late.json()["error"]["result_code"] == "stage_expired"  # type: ignore[attr-defined]
        assert r.mode() == "shadow"
        assert r.promotion(paper=PAPER)["stage"] is None


def test_a_kill_switch_set_during_the_cool_off_refuses_the_commit() -> None:
    with rig() as r:
        stage = _stage(r)
        kill = r.post("kill", {"idempotency_key": key(9), "confirm": PROFILE})
        assert kill.json()["data"]["result_code"] == "kill_on"
        r.advance(COOL_OFF_S)

        refused = _commit(r, stage, 2)

        assert refused.json()["error"]["result_code"] == "kill_switch_active"  # type: ignore[attr-defined]
        assert r.mode() == "shadow"


def test_cancel_closes_the_stage() -> None:
    with rig() as r:
        stage = _stage(r)
        cancelled = r.post("promote-cancel", {"idempotency_key": key(2), "stage_id": stage})
        assert cancelled.json()["data"]["result_code"] == "cancelled"
        r.clock.advance(COOL_OFF_S)

        again = _commit(r, stage, 3)

        assert again.json()["error"]["result_code"] == "stage_not_pending"  # type: ignore[attr-defined]
        assert r.mode() == "shadow"


# --- syarat CLI yang sama (sabotase) ---------------------------------------------------------


def test_a_requirement_failing_in_the_cli_fails_on_the_web(monkeypatch: pytest.MonkeyPatch) -> None:
    with rig() as r:
        monkeypatch.setattr("taos.promote.SHADOW_DAYS", 30)  # aturan CLI diperketat
        cli = promote(PROFILE, paper_profile=PAPER, now=lambda: NOW)
        data = r.promotion(paper=PAPER)
        refused = r.post("promote", body(1))

    assert not cli.ready
    assert "days in shadow" in {c.name for c in cli.criteria if not c.ok}
    assert "days_in_shadow" in _ids(data, "fail")
    days = next(i for i in data["checklist"] if i["id"] == "days_in_shadow")
    assert (days["value"], days["threshold"], days["source"]) == ("8", ">= 30", "cli")
    assert refused.status_code == 409
    assert refused.json()["error"]["result_code"] == "not_ready"


def test_missing_paper_comparison_fails_exactly_like_the_cli() -> None:
    with rig() as r:
        cli = promote(PROFILE, now=lambda: NOW)
        data = r.promotion()
        refused = r.post("promote", body(1, paper_profile=None))

    assert "compared with paper" in {c.name for c in cli.criteria if not c.ok}
    assert "compared_with_paper" in _ids(data, "fail")
    assert refused.json()["error"]["result_code"] == "not_ready"


def test_promote_without_paper_profile_is_not_ready() -> None:
    with rig() as r:
        payload = body(1)
        del payload["paper_profile"]
        refused = r.post("promote", payload)
        history = r.get("promotion/history").json()["data"]

    assert refused.json()["error"]["result_code"] == "not_ready"
    assert history[0]["event"] == "refused"
    assert "compared_with_paper" in history[0]["failed"]


# --- tanpa override -----------------------------------------------------------------------


@pytest.mark.parametrize("extra", ["override", "force", "skip_checks", "ignore"])
def test_there_is_no_override_key(extra: str) -> None:
    with rig(seeded=False) as r:
        refused = r.post("promote", body(1, **{extra: True}))
        assert r.mode() == "shadow"

    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "bad_request"


def test_no_action_spec_offers_an_override() -> None:
    keys = {k for spec in SPECS.values() for k in spec.keys}
    assert not {k for k in keys if any(w in k for w in ("override", "force", "skip"))}


def test_typed_confirmation_of_profile_and_mode_is_required() -> None:
    with rig() as r:
        wrong_profile = r.post("promote", body(1, confirm="other"))
        wrong_mode = r.post("promote", body(2, confirm_mode="live"))
        stage = _stage(r, 3)
        r.advance(COOL_OFF_S)
        payload = {"idempotency_key": key(4), "confirm": PROFILE, "confirm_mode": "live",
                   "stage_id": stage}  # fmt: skip
        wrong_commit = r.post("promote-commit", payload)

    assert wrong_profile.json()["error"]["code"] == "confirm_mismatch"
    assert wrong_mode.json()["error"]["code"] == "confirm_mismatch"
    assert wrong_commit.json()["error"]["code"] == "confirm_mismatch"


# --- penolakan -----------------------------------------------------------------------------


def _refusal(r: Rig) -> str:
    response = r.post("promote", body(1))
    assert response.status_code == 409, response.text
    return str(response.json()["error"]["result_code"])


def test_refused_while_a_kill_switch_is_active() -> None:
    with rig() as r:
        done = r.post("kill", {"idempotency_key": key(9), "venue": "binance", "confirm": PROFILE})
        assert done.json()["data"]["result_code"] == "kill_on"
        assert _refusal(r) == "kill_switch_active"


def test_refused_while_reconciliation_is_unhealthy() -> None:
    with rig() as r:
        r.trades("INSERT INTO reconciliations (id, venue, status, at) VALUES ('r2', 'binance',"
                 " 'error', ?)", ((NOW - timedelta(seconds=5)).isoformat(),))  # fmt: skip
        assert _refusal(r) == "reconciliation_unhealthy"


def test_refused_when_the_last_reconciliation_is_stale() -> None:
    with rig() as r:
        r.clock.advance(3600)
        assert _refusal(r) == "reconciliation_unhealthy"


def test_refused_while_a_tx_fee_is_pending() -> None:
    with rig() as r:
        r.trades("INSERT INTO tx_fees (venue, tx_id, symbol, native_asset, at, recorded_at)"
                 " VALUES ('binance', 'sig1', 'BTC/USDT', 'SOL', ?, ?)",
                 (NOW.isoformat(), NOW.isoformat()))  # fmt: skip
        assert _refusal(r) == "tx_fees_pending"


def test_refused_without_privilege_separation() -> None:
    with rig() as r:
        r.facts.privsep = "warn"
        assert _refusal(r) == "privsep_missing"


def test_refused_while_a_restart_is_pending() -> None:
    with rig(running=SHADOW.replace("mode: shadow", "mode: live_micro")) as r:
        assert _refusal(r) == "restart_pending"


def test_refused_when_the_daemon_is_not_running() -> None:
    with rig() as r:
        r.paths.root.joinpath("rpc-ui.sock").unlink()
        # Socket UI hilang = dashboard tidak bisa bertanya ke daemon (sama dengan daemon mati).
        response = r.post("promote", body(1))
        data = r.promotion(paper=PAPER)

    assert response.status_code == 503
    assert data["evaluated"] is False
    assert data["checklist"] == []
    assert data["reason"] in {"daemon_down", "daemon_no_ui_socket"}


def test_paper_profile_needs_a_new_profile() -> None:
    with rig(config=PAPER_CONFIG, seeded=False) as r:
        data = r.promotion()
        refused = r.post("promote", body(1, target="shadow", confirm_mode="shadow"))

    assert data["next"]["mode"] == "shadow"
    assert data["next"]["applies_here"] is False
    assert refused.json()["error"]["result_code"] == "new_profile_required"


PAPER_CONFIG = (
    "mode: paper\nequity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n"
    "dashboard:\n  auth: tailnet\n  operators: [alice@example.com]\n"
)


# --- demosi ---------------------------------------------------------------------------------

LIVE = SHADOW.replace("mode: shadow", "mode: live_micro")


def test_demote_needs_confirmation_but_no_delay_even_with_a_kill_switch() -> None:
    with rig(config=LIVE, running=LIVE) as r:
        r.post("kill", {"idempotency_key": key(9), "confirm": PROFILE})
        no_confirm = r.post("demote", {"idempotency_key": key(1), "target": "shadow"})
        done = r.post("demote", {"idempotency_key": key(2), "target": "shadow",
                                 "confirm": PROFILE})  # fmt: skip
        mode = r.mode()

    assert no_confirm.json()["error"]["code"] == "confirm_mismatch"
    data = done.json()["data"]
    assert (data["status"], data["result_code"]) == ("done", "demoted")
    assert mode == "shadow"


def test_demote_refused_while_positions_are_open() -> None:
    with rig(config=LIVE, running=LIVE) as r:
        r.facts.positions = 2
        refused = r.post("demote", {"idempotency_key": key(1), "target": "shadow",
                                    "confirm": PROFILE})  # fmt: skip
        mode = r.mode()

    assert refused.json()["error"]["result_code"] == "positions_open"
    assert mode == "live_micro"


def test_demote_to_a_mode_that_is_not_lower_is_refused() -> None:
    with rig() as r:
        refused = r.post("demote", {"idempotency_key": key(1), "target": "paper",
                                    "confirm": PROFILE})  # fmt: skip

    assert refused.json()["error"]["result_code"] == "not_demotable"


# --- jejak ----------------------------------------------------------------------------------


def test_success_and_refusal_are_in_history_audit_and_web_actions() -> None:
    with rig() as r:
        r.facts.privsep = "fail"
        _refusal(r)
        r.facts.privsep = "ok"
        stage = _stage(r, 2)
        r.advance(COOL_OFF_S)
        _commit(r, stage, 3)
        history = r.get("promotion/history").json()["data"]
        audit = r.get("audit", kind="promotion").json()["data"]
        web = r.get("audit", kind="web_action").json()["data"]

    assert [h["event"] for h in history] == ["applied", "staged", "refused"]
    assert history[2]["code"] == "privsep_missing"
    assert history[2]["source"] == "web"
    assert history[0]["actor"] == "operator:web:alice@example.com"
    assert [a["summary_code"] for a in audit] == ["promotion_applied", "promotion_staged",
                                                  "promotion_refused"]  # fmt: skip
    codes = {(w["fields"]["action"], w["summary_code"]) for w in web}
    assert ("promote", "web_action_refused") in codes
    assert ("promote-commit", "web_action_done") in codes


def test_cli_yes_is_journaled_as_cli() -> None:
    with rig() as r:
        result = promote(PROFILE, paper_profile=PAPER, yes=True, now=lambda: NOW)
        history = r.get("promotion/history").json()["data"]
        with closing(db.open_database(r.paths.state_db, "state")) as conn:
            count = conn.execute("SELECT COUNT(*) FROM promotion_events").fetchone()[0]

    assert result.applied
    assert count == 1
    assert (history[0]["event"], history[0]["source"], history[0]["actor"]) == (
        "applied", "cli", "operator:cli")  # fmt: skip


# --- dashboard yang disusupi: daemon menegakkan sendiri ------------------------------------


def _direct(r: Rig, action: str, payload: dict[str, object]) -> dict[str, object]:
    identity = {"login": "alice@example.com", "node": "n", "node_id": "id", "tags": []}
    return r.web.service.action({"action": action, "identity": identity, "peer": "100.1.1.1",
                                 "body": payload})  # fmt: skip


def test_the_daemon_enforces_the_cool_off_without_the_dashboard() -> None:
    with rig() as r:
        staged = _direct(r, "promote", body(1))
        stage = staged["result"]["stage_id"]  # type: ignore[index]
        commit = {"idempotency_key": key(2), "confirm": PROFILE, "confirm_mode": "live_micro",
                  "stage_id": stage}  # fmt: skip
        early = _direct(r, "promote-commit", commit)
        forced = _direct(r, "promote-commit", {**commit, "idempotency_key": key(3),
                                               "override": True})  # fmt: skip
        second = _direct(r, "promote", body(4))
        mode = r.mode()

    assert staged["result_code"] == "staged"
    assert (early["status"], early["result_code"]) == ("refused", "cool_off")
    assert (forced["status"], forced["result_code"]) == ("refused", "bad_request")
    assert second["result_code"] == "already_staged"
    assert mode == "shadow"


def test_the_daemon_reevaluates_instead_of_trusting_the_dashboard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with rig() as r:
        stage = _stage(r)
        r.advance(COOL_OFF_S)
        monkeypatch.setattr("taos.promote.SHADOW_DAYS", 30)  # syarat CLI berubah setelah stage
        refused = _commit(r, stage, 2)
        mode = r.mode()

    assert refused.json()["error"]["result_code"] == "not_ready"  # type: ignore[attr-defined]
    assert mode == "shadow"
