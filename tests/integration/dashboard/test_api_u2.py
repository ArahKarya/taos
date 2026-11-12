"""API v1 tahap U2 (B59): kontrak vs fixture, isolasi profil, redaksi, cursor, hanya-baca."""

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from taos.config.profile import ProfilePaths
from taos.dashboard.daemon import DaemonReader
from taos.dashboard.paging import encode_cursor
from taos.runtime import profile_lock
from tests.integration.dashboard.api_seed import fake_daemon
from tests.integration.dashboard.seed import TOKEN, make_profile
from tests.integration.dashboard.test_api import _floats, _shape  # pyright: ignore[reportPrivateUsage]
from tests.integration.dashboard.test_server import OTHER_TOKEN, serving
from tests.integration.dashboard.u2_seed import LEAKS, seed_u2

FIXTURES = Path(__file__).parents[2] / "fixtures" / "ui_api" / "u2"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
ENDPOINTS = {
    "logs": "logs",
    "audit": "audit",
    "strategy_detail": "strategies/momentum",
    "strategy_errors": "strategy-errors",
    "events": "events",
    "research": "research",
    "pipeline_run": "pipeline/runs/{run}",
    "agent_sessions": "agent/sessions",
    "agent_memory": "agent/memory",
}
DYNAMIC = {"fields", "params", "risk_overrides", "counts", "tool_calls"}


@pytest.fixture
def demo() -> Iterator[ProfilePaths]:
    paths = make_profile("demo")
    seed_u2(paths)
    with profile_lock(paths):
        yield paths


@pytest.fixture
def url(demo: ProfilePaths) -> Iterator[str]:
    other = make_profile("other", token=OTHER_TOKEN)
    seed_u2(other)
    with serving(("demo", "other"), daemon=DaemonReader(caller=fake_daemon())) as base:
        yield base


def _run_id(paths: ProfilePaths) -> str:
    from taos.journal import db  # noqa: PLC0415 - hanya untuk mencari id run seed

    conn = db.connect(paths.state_db)
    try:
        row = conn.execute("SELECT id FROM pipeline_runs WHERE name = 'scan-brief'").fetchone()
    finally:
        conn.close()
    return str(row[0])


def _path(name: str, demo: ProfilePaths) -> str:
    return ENDPOINTS[name].format(run=_run_id(demo))


def _get(url: str, path: str, **params: str) -> httpx.Response:
    return httpx.get(f"{url}/api/v1/profiles/demo/{path}", headers=AUTH, params=params)


def _strip_dynamic(value: Any) -> Any:
    if isinstance(value, dict):
        items: dict[str, Any] = value
        return {k: ({} if k in DYNAMIC else _strip_dynamic(v)) for k, v in items.items()}
    if isinstance(value, list):
        return [_strip_dynamic(v) for v in value]  # pyright: ignore[reportUnknownVariableType]
    return value


@pytest.mark.parametrize("name", sorted(ENDPOINTS))
def test_endpoint_matches_fixture_shape(url: str, demo: ProfilePaths, name: str) -> None:
    response = _get(url, _path(name, demo))

    assert response.status_code == 200, response.text
    body = response.json()
    fixture = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    assert _shape(_strip_dynamic(fixture), _strip_dynamic(body)) == []
    assert _floats(body) == []
    if isinstance(body["data"], list):
        assert body["data"], f"{name} returned no rows"


@pytest.mark.parametrize("name", sorted(ENDPOINTS))
def test_forbidden_profile_is_identical_to_unknown(url: str, demo: ProfilePaths, name: str) -> None:
    path = _path(name, demo)
    other = httpx.get(f"{url}/api/v1/profiles/other/{path}", headers=AUTH)
    unknown = httpx.get(f"{url}/api/v1/profiles/nope/{path}", headers=AUTH)

    assert other.status_code == unknown.status_code == 404
    assert other.content == unknown.content


@pytest.mark.parametrize("name", sorted(ENDPOINTS))
def test_unauthenticated_is_401(url: str, demo: ProfilePaths, name: str) -> None:
    response = httpx.get(f"{url}/api/v1/profiles/demo/{_path(name, demo)}")

    assert response.status_code == 401


@pytest.mark.parametrize("name", sorted(ENDPOINTS))
def test_planted_secrets_never_leave(url: str, demo: ProfilePaths, name: str) -> None:
    text = _get(url, _path(name, demo)).text

    for leaked in LEAKS:
        assert leaked not in text, (name, leaked)


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
@pytest.mark.parametrize("name", sorted(ENDPOINTS))
def test_no_state_changing_method(url: str, demo: ProfilePaths, name: str, method: str) -> None:
    response = httpx.request(method, f"{url}/api/v1/profiles/demo/{_path(name, demo)}",
                             headers=AUTH, json={})  # fmt: skip

    assert response.status_code == 405


def _digest(paths: ProfilePaths) -> dict[str, str]:
    files = [paths.trades_db, paths.state_db, *sorted(paths.logs.iterdir())]
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}


def test_reading_every_endpoint_changes_no_file(url: str, demo: ProfilePaths) -> None:
    before = _digest(demo)
    for name in ENDPOINTS:
        assert _get(url, _path(name, demo)).status_code == 200
    _get(url, "decisions", strategy="momentum")

    assert _digest(demo) == before


# --- cursor --------------------------------------------------------------------------------

PAGED = {"logs": "ii", "audit": "ssi", "events": "si", "agent/sessions": "si"}


@pytest.mark.parametrize("path", sorted(PAGED))
@pytest.mark.parametrize(
    "cursor",
    ["!!!", "WyJ4Il0", encode_cursor("orders:open", ["2026", 1]), encode_cursor("logs", ["a"])],
)
def test_bad_cursor(url: str, path: str, cursor: str) -> None:
    response = _get(url, path, cursor=cursor)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad_cursor"


def test_cursor_is_bound_to_filters(url: str) -> None:
    first = _get(url, "logs", limit="1").json()["meta"]["next_cursor"]
    other = _get(url, "logs", limit="1", level="error", cursor=first)

    assert first is not None
    assert other.status_code == 400
    assert other.json()["error"]["code"] == "bad_cursor"


def test_cursor_arity_and_types_are_checked(url: str) -> None:
    for scope, key in (("logs:::", ["1", 2]), ("logs:::", [1, 2, 3]), ("audit:", ["a", "b"])):
        path = "logs" if scope.startswith("logs") else "audit"
        response = _get(url, path, cursor=encode_cursor(scope, key))
        assert response.json()["error"]["code"] == "bad_cursor", (scope, key)


# --- logs ----------------------------------------------------------------------------------


def test_logs_newest_first_with_traceback_detail(url: str) -> None:
    data = _get(url, "logs").json()["data"]

    assert [r["level"] for r in data] == ["WARNING", "ERROR", "INFO"]
    assert data[1]["detail"] is not None
    assert "ValueError" in data[1]["detail"]
    assert data[0]["ts"].endswith("Z")


@pytest.mark.parametrize(
    ("params", "levels"),
    [
        ({"level": "warning"}, ["WARNING", "ERROR"]),
        ({"source": "taos.oms"}, ["ERROR"]),
        ({"q": "fell back"}, ["WARNING"]),
    ],
)
def test_logs_filters(url: str, params: dict[str, str], levels: list[str]) -> None:
    data = _get(url, "logs", **params).json()["data"]

    assert [r["level"] for r in data] == levels


@pytest.mark.parametrize(
    "params",
    [{"level": "loud"}, {"source": "Taos OMS"}, {"source": "x" * 65}, {"q": "x" * 101},
     {"limit": "201"}],
)  # fmt: skip
def test_logs_bad_params(url: str, params: dict[str, str]) -> None:
    response = _get(url, "logs", **params)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad_request"


def test_logs_paginate(url: str) -> None:
    first = _get(url, "logs", limit="2").json()
    second = _get(url, "logs", limit="2", cursor=first["meta"]["next_cursor"]).json()

    assert len(first["data"]) == 2
    assert [r["level"] for r in second["data"]] == ["INFO"]
    assert second["meta"]["next_cursor"] is None


def test_logs_without_file_are_empty_not_error(url: str, demo: ProfilePaths) -> None:
    (demo.logs / "taos.log").unlink()
    body = _get(url, "logs").json()

    assert body["data"] == []
    assert body["meta"]["available"] is False


# --- audit ---------------------------------------------------------------------------------


def test_audit_lists_each_recorded_kind_once(url: str) -> None:
    data = _get(url, "audit", limit="200").json()["data"]
    codes = [(i["kind"], i["summary_code"]) for i in data]

    assert ("kill_switch", "loss_limit_trip") in codes
    assert ("tx_fee_waiver", "tx_fee_waived") in codes
    assert codes.count(("reconciliation", "reconciliation_mismatch")) == 1  # awal episode saja
    assert ("operator_order", "operator_order") in codes
    assert ("guardian", "guardian_triggered") in codes
    assert ("guardian", "guardian_executed") in codes
    assert all(i["fields"].get("event") != "registered" for i in data)
    assert codes.count(("strategy_curation", "strategy_status_changed")) == 1
    assert ("strategy_review", "strategy_activated") in codes
    assert ("memory_proposal", "memory_proposal_accepted") in codes
    assert ("webhook_session", "webhook_wake") in codes
    assert ("risk_config", "risk_config_first_seen") in codes
    runs = [i for i in data if i["kind"] == "pipeline_run"]
    assert [r["fields"]["trigger_kind"] for r in runs] == ["cli"]  # jadwal tidak masuk audit
    ats = [i["at"] for i in data]
    assert ats == sorted(ats, reverse=True)


def test_audit_pages_cover_the_feed_exactly_once(url: str) -> None:
    full = [i["id"] for i in _get(url, "audit", limit="200").json()["data"]]
    seen: list[str] = []
    cursor: str | None = None
    for _ in range(50):
        params = {"limit": "2", **({"cursor": cursor} if cursor else {})}
        body = _get(url, "audit", **params).json()
        seen.extend(i["id"] for i in body["data"])
        cursor = body["meta"]["next_cursor"]
        if cursor is None:
            break

    assert seen == full


def test_audit_kind_filter(url: str) -> None:
    data = _get(url, "audit", kind="guardian").json()["data"]
    bad = _get(url, "audit", kind="config_edit")  # U5: `promotion` kini jenis audit sah

    assert {i["kind"] for i in data} == {"guardian"}
    assert bad.status_code == 400


def test_audit_without_state_db_keeps_trades_kinds(url: str, demo: ProfilePaths) -> None:
    demo.state_db.unlink()
    body = _get(url, "audit", limit="200").json()

    assert body["meta"]["state_available"] is False
    assert {i["kind"] for i in body["data"]} >= {"kill_switch", "operator_order"}
    assert "webhook_session" not in {i["kind"] for i in body["data"]}


# --- strategi ------------------------------------------------------------------------------


def test_strategy_detail(url: str) -> None:
    data = _get(url, "strategies/momentum").json()["data"]

    assert [(s["type"], s["role"]) for s in data["signals"]] == [
        ("ema_cross", "trigger"), ("regime", "filter"), ("event", "filter"),
    ]  # fmt: skip
    assert data["signals"][2]["params"]["declared_role"] == "trigger"
    assert data["review"]["matches_file"] is True
    assert data["risk_overrides"] == {"max_position_pct": "10"}
    assert data["playbook"]["markdown"].startswith("# Momentum")
    assert data["backtests"] == {"persisted": True, "note_code": None, "recent": []}
    assert [c["status_after"] for c in data["curation"]] == ["watch", "watch"]


def test_strategy_review_mismatch_after_edit(url: str, demo: ProfilePaths) -> None:
    skill = demo.skills / "momentum" / "SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8") + "\nedited\n", encoding="utf-8")

    assert _get(url, "strategies/momentum").json()["data"]["review"]["matches_file"] is False


@pytest.mark.parametrize("name", ["nope", "broken", "..", "%2e%2e", "Momentum", "a" * 65])
def test_strategy_detail_404(url: str, name: str) -> None:
    response = _get(url, f"strategies/{name}")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_strategy_errors(url: str) -> None:
    data = _get(url, "strategy-errors").json()["data"]

    assert [e["folder"] for e in data] == ["broken"]


def test_decisions_strategy_filter(url: str) -> None:
    hit = _get(url, "decisions", strategy="momentum").json()["data"]
    miss = _get(url, "decisions", strategy="nope").json()["data"]
    rejected = _get(url, "decisions", strategy="momentum", outcome="rejected").json()["data"]

    assert len(hit) == 2
    assert miss == []
    assert [d["outcome"] for d in rejected] == ["rejected"]


# --- riset, pipeline, agent ----------------------------------------------------------------


def test_events_active_flag_and_filters(url: str) -> None:
    data = _get(url, "events").json()["data"]
    miss = _get(url, "events", symbol="ETH/USDT").json()["data"]

    assert [(e["id"], e["active"]) for e in data] == [("e-new", True), ("e-old", False)]
    assert miss == []


def test_research_reports_channels_without_reading_secrets(url: str) -> None:
    data = _get(url, "research").json()["data"]

    assert {c["name"] for c in data["channels"]} >= {"github", "web"}
    assert all(c["secrets_checked"] is False for c in data["channels"])
    assert data["event_feeds"] == [
        {"strategy": "momentum", "symbol": "BTC/USDT", "last_attempt_at": data["event_feeds"][0]
         ["last_attempt_at"], "last_outcome": "ok", "last_event_at": data["event_feeds"][0]
         ["last_event_at"], "last_bias": "bullish"}
    ]  # fmt: skip


def test_pipeline_run_dag(url: str, demo: ProfilePaths) -> None:
    data = _get(url, f"pipeline/runs/{_run_id(demo)}").json()["data"]
    tasks = {t["key"]: t for t in data["tasks"]}

    assert data["trigger_kind"] == "cli"
    assert tasks["final"]["depends_on"] == ["scan"]
    assert tasks["final"]["proposal"]["label"] == "usulan, bukan order"
    assert "<script>" in tasks["final"]["proposal"]["text"]  # teks apa adanya: UI merender teks
    assert tasks["scan"]["proposal"] is None
    assert _get(url, "pipeline/runs/nope").status_code == 404


def test_agent_sessions_metadata_only(url: str) -> None:
    data = _get(url, "agent/sessions").json()["data"]
    sub = _get(url, "agent/sessions", origin="subagent").json()["data"]
    bad = _get(url, "agent/sessions", origin="root")

    assert [s["id"] for s in data] == ["s-hook", "s-sub", "s-op"]
    assert [(s["id"], s["parent_id"]) for s in sub] == [("s-sub", "s-op")]
    assert sub[0]["messages"] == 1
    assert sub[0]["tool_calls"] == {"failed": 1}
    assert "content" not in json.dumps(sub)
    assert bad.status_code == 400


def test_agent_memory(url: str) -> None:
    data = _get(url, "agent/memory").json()["data"]

    assert data["agent_notes"]["entries"][0] == "spreads widen late"
    assert data["operator_profile"] == {"entries": [], "updated_at": None, "truncated": False}
    assert data["proposals"] == {"pending": 1}
    assert data["last_review"]["status"] == "done"


@pytest.mark.parametrize("path", ["events", "agent/sessions", "agent/memory", "research"])
def test_state_endpoints_without_state_db(url: str, demo: ProfilePaths, path: str) -> None:
    demo.state_db.unlink()
    response = _get(url, path)

    if path == "research":
        assert response.status_code == 200
        assert response.json()["data"]["event_feeds"] == []
    else:
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "unavailable"


def test_concurrent_log_scans_are_limited(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from taos.dashboard import api_logs  # noqa: PLC0415

    held = [api_logs.SCANS.acquire(blocking=False) for _ in range(api_logs.MAX_SCANS)]
    try:
        response = _get(url, "logs")
    finally:
        for _ in held:
            api_logs.SCANS.release()

    assert all(held)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "busy"
    assert response.headers["retry-after"] == "1"
    assert _get(url, "logs").status_code == 200


def test_strategy_yaml_error_keeps_only_position(url: str, demo: ProfilePaths) -> None:
    bad = demo.skills / "yamlbad"
    bad.mkdir()
    (bad / "SKILL.md").write_text("---\nname: yamlbad\nnote: [shortpw123\n---\n", encoding="utf-8")
    errors = {e["folder"]: e["error"] for e in _get(url, "strategy-errors").json()["data"]}

    assert "shortpw123" not in errors["yamlbad"]
    assert "line" in errors["yamlbad"]


def test_symlinked_or_huge_skill_files_are_refused(
    url: str, demo: ProfilePaths, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text((demo.skills / "momentum" / "SKILL.md").read_text(encoding="utf-8"))
    linked = demo.skills / "linked"
    linked.mkdir()
    (linked / "SKILL.md").symlink_to(outside)
    huge = demo.skills / "huge"
    huge.mkdir()
    (huge / "SKILL.md").write_text("---\n" + "x" * 300_000 + "\n---\n", encoding="utf-8")
    errors = {e["folder"]: e["error"] for e in _get(url, "strategy-errors").json()["data"]}

    assert "symlink" in errors["linked"]
    assert "too large" in errors["huge"]
    assert _get(url, "strategies/linked").status_code == 404
