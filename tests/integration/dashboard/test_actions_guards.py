"""U3 (B60): penjaga aksi tulis web — Origin, header khusus, JSON, identitas, konfirmasi ketik,
idempotensi, batas laju, audit untuk sukses DAN penolakan, dan daemon yang memeriksa ulang."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from typing import Any

import httpx
import pytest

from taos.rpc.client import call
from taos.rpc.server import ui_socket_path
from tests.fake_localapi import whois_body
from tests.integration.dashboard.actions_env import LOGIN, PROFILE, Rig, key, rig


@pytest.fixture
def r() -> Iterator[Rig]:
    with rig() as built:
        yield built


def _kill_state(r: Rig) -> str | None:
    return r.runtime.oms.killswitch.state().global_mode


def _actions(r: Rig) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(r.paths.state_db)) as conn:
        return conn.execute(
            "SELECT action, login, status, result_code, peer FROM ui_actions ORDER BY rowid"
        ).fetchall()


def _kill(r: Rig, n: int = 0, headers: dict[str, str] | None = None) -> httpx.Response:
    return r.post("kill", {"idempotency_key": key(n), "confirm": PROFILE}, **(headers or {}))


def test_kill_succeeds_and_is_audited(r: Rig) -> None:
    response = _kill(r)

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert (data["status"], data["result_code"], data["replayed"]) == ("done", "kill_on", False)
    assert data["result"] == {"scope": "global", "venue": None, "cancelled": 0}
    assert _kill_state(r) == "kill"
    assert _actions(r) == [("kill", LOGIN, "done", "kill_on", "127.0.0.1")]
    with closing(sqlite3.connect(r.paths.trades_db)) as conn:
        actor = conn.execute("SELECT actor, trigger FROM kill_switch_events").fetchall()
    assert actor == [(f"operator:web:{LOGIN}", "operator")]
    audit = r.get("audit", kind="web_action").json()["data"]
    assert audit[0]["summary_code"] == "web_action_done"
    assert audit[0]["fields"]["login"] == LOGIN


@pytest.mark.parametrize(
    ("headers", "code"),
    [
        ({"Origin": ""}, "forbidden"),
        ({"Origin": "http://evil.example"}, "forbidden"),
        ({"Sec-Fetch-Site": "same-site"}, "forbidden"),
        ({"X-TAOS-Action": ""}, "missing_action_header"),
        ({"X-TAOS-Action": "yes"}, "missing_action_header"),
    ],
)
def test_origin_and_custom_header_are_required(r: Rig, headers: dict[str, str], code: str) -> None:
    response = _kill(r, headers=headers)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == code
    assert _kill_state(r) is None
    assert _actions(r) == [("kill", LOGIN, "refused", code, "127.0.0.1")]


def test_sabotage_same_request_with_guards_satisfied_does_kill(r: Rig) -> None:
    """Bukti test penjaga di atas bermakna: permintaan yang sama dengan header benar mematikan."""
    assert _kill(r).status_code == 200
    assert _kill_state(r) == "kill"


def test_json_content_type_is_required(r: Rig) -> None:
    url = f"{r.url}/api/v1/profiles/{PROFILE}/actions/kill"
    headers = {"Origin": r.url, "X-TAOS-Action": "1"}
    form = httpx.post(url, data={"confirm": PROFILE}, headers=headers)
    text = httpx.post(url, content=b"{}", headers={**headers, "Content-Type": "text/plain"})
    big = httpx.post(url, content=b"{" + b" " * 9000 + b"}",
                     headers={**headers, "Content-Type": "application/json"})  # fmt: skip

    assert form.status_code == 415
    assert text.status_code == 415
    assert big.status_code == 413
    assert _kill_state(r) is None


def test_get_on_action_is_405(r: Rig) -> None:
    response = httpx.get(f"{r.url}/api/v1/profiles/{PROFILE}/actions/kill")

    assert response.status_code == 405
    assert response.headers["Allow"] == "POST"


def test_unknown_profile_and_action_are_404(r: Rig) -> None:
    headers = {"Origin": r.url, "X-TAOS-Action": "1"}
    other = httpx.post(f"{r.url}/api/v1/profiles/nope/actions/kill", json={}, headers=headers)
    action = r.post("set-limits", {"idempotency_key": key()})

    assert other.status_code == 404
    assert action.status_code == 404


def test_typed_confirmation(r: Rig) -> None:
    wrong = r.post("kill", {"idempotency_key": key(1), "confirm": "Demo"})
    missing = r.post("kill", {"idempotency_key": key(2)})

    assert wrong.status_code == 400
    assert wrong.json()["error"]["code"] == "confirm_mismatch"
    assert missing.json()["error"]["code"] == "confirm_mismatch"
    assert _kill_state(r) is None
    assert [row[3] for row in _actions(r)] == ["confirm_mismatch", "confirm_mismatch"]


def test_resume_needs_a_reason(r: Rig) -> None:
    response = r.post("resume", {"idempotency_key": key(), "confirm": PROFILE, "reason": "  "})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "reason_required"


def test_unknown_body_keys_are_refused(r: Rig) -> None:
    response = r.post("kill", {"idempotency_key": key(), "confirm": PROFILE, "limit": "100"})

    assert response.status_code == 400
    assert _kill_state(r) is None


def test_unknown_login_is_403_and_audited(r: Rig) -> None:
    r.api.set("127.0.0.1", whois_body("mallory@example.com"))

    response = _kill(r)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "not_operator"
    assert _kill_state(r) is None
    assert _actions(r) == [("kill", "mallory@example.com", "refused", "not_operator", "127.0.0.1")]


def test_no_whois_is_403_identity_unavailable(r: Rig) -> None:
    r.api.answers.clear()  # tailscaled tidak mengenal peer ini

    response = _kill(r)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "identity_unavailable"
    assert _actions(r) == [("kill", None, "refused", "identity_unavailable", "127.0.0.1")]


def test_tagged_node_is_403(r: Rig) -> None:
    r.api.set("127.0.0.1", whois_body(LOGIN, tags=("tag:ci",)))

    assert _kill(r).json()["error"]["code"] == "tagged_node"


def test_idempotency_replays_and_detects_conflicts(r: Rig) -> None:
    first = _kill(r, 7).json()["data"]
    second = _kill(r, 7).json()["data"]
    conflict = r.post("kill", {"idempotency_key": key(7), "confirm": PROFILE, "venue": "paper"})

    assert second["replayed"] is True
    assert second["action_id"] == first["action_id"]
    assert second["result_code"] == "kill_on"
    with closing(sqlite3.connect(r.paths.trades_db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM kill_switch_events").fetchone()[0] == 1
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "idempotency_conflict"


def test_rate_limit_per_identity(r: Rig) -> None:
    codes = [_kill(r, n).status_code for n in range(7)]

    assert codes == [200] * 6 + [429]
    assert _actions(r)[-1][3] == "rate_limited"


def test_daemon_rechecks_identity_from_its_own_config(r: Rig) -> None:
    """Dashboard yang disusupi memanggil socket UI langsung dengan identitas karangan."""
    body = {"idempotency_key": key(), "confirm": PROFILE}
    forged = {"login": "mallory@example.com", "node": "x", "node_id": "nX", "tags": []}
    params = {"action": "kill", "identity": forged, "peer": "100.64.0.9", "body": body}

    reply = call(ui_socket_path(r.paths), "ui.action", params)
    no_identity = call(ui_socket_path(r.paths), "ui.action", {**params, "identity": None})

    assert (reply["status"], reply["result_code"]) == ("refused", "not_operator")
    assert no_identity["result_code"] == "identity_unavailable"
    assert _kill_state(r) is None


def test_daemon_revalidates_the_body(r: Rig) -> None:
    identity = {"login": LOGIN, "node": "n", "node_id": "nX1yZ2CNTRL", "tags": []}
    body = {"idempotency_key": key(), "confirm": "wrong"}

    reply = call(ui_socket_path(r.paths), "ui.action",
                 {"action": "kill", "identity": identity, "peer": "p", "body": body})  # fmt: skip

    assert reply["result_code"] == "confirm_mismatch"
    assert _kill_state(r) is None


def test_daemon_in_token_mode_refuses_every_action() -> None:
    config = "equity_allocation: 1000\nrisk:\n  allowlist:\n    paper: [BTC/USDT]\n"
    with rig(config) as built:
        response = _kill(built)
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "token_mode"
        assert _kill_state(built) is None


def test_capabilities_endpoint(r: Rig) -> None:
    data = r.get("actions").json()["data"]

    assert data["available"] is True
    assert data["daemon"]["ui_socket"] is True
    assert data["chat"]["available"] is True
    assert {a["name"] for a in data["actions"]} >= {"kill", "panic", "resume", "chat"}
