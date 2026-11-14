"""API v1 control room (U1, B58): kontrak vs fixture, auth JSON, isolasi profil, tanpa float."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from taos.config.profile import ProfilePaths, profile_paths
from taos.dashboard.daemon import DaemonReader
from taos.runtime import profile_lock
from tests.integration.dashboard.api_seed import fake_daemon, seed_api
from tests.integration.dashboard.seed import TOKEN, make_profile
from tests.integration.dashboard.test_server import OTHER_TOKEN, serving

FIXTURES = Path(__file__).parents[2] / "fixtures" / "ui_api"
PROFILE_ENDPOINTS = {
    "overview": "overview",
    "equity": "equity",
    "positions": "positions",
    "orders": "orders?state=all",
    "trades": "trades",
    "fills": "fills",
    "decisions": "decisions",
    "strategies": "strategies",
    "signals": "signals",
    "jobs": "jobs",
    "pipeline": "pipeline",
    "llm_costs": "llm-costs",
    "risk": "risk",
    "candles": "candles?symbol=BTC/USDT&timeframe=1h",
    "kill_switch": "kill-switch",
}


def _auth(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def demo() -> Iterator[ProfilePaths]:
    paths = make_profile("demo")
    seed_api(paths)
    with profile_lock(paths):  # "daemon berjalan": pemegang lock profil
        yield paths


@pytest.fixture
def url(demo: ProfilePaths) -> Iterator[str]:
    other = make_profile("other", token=OTHER_TOKEN)
    seed_api(other)
    reader = DaemonReader(caller=fake_daemon())
    with serving(("demo", "other"), daemon=reader) as base:
        yield base


FREE_MAPS = {"counts", "venues", "allowlist"}


def _shape(  # noqa: PLR0911 - satu cabang per jenis nilai JSON
    expected: Any, actual: Any, where: str = "$"
) -> list[str]:
    """Kunci dan tipe JSON sama dengan fixture; `null` cocok dengan tipe apa pun."""
    if expected is None or actual is None:
        return []
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return [f"{where}: expected object"]
        exp: dict[str, Any] = expected
        act: dict[str, Any] = actual
        if where.rsplit(".", 1)[-1] in FREE_MAPS:  # kunci dinamis (status, venue)
            return []
        if set(exp) != set(act):
            return [f"{where}: keys {sorted(set(exp) ^ set(act))}"]
        return [p for k in exp if k in act for p in _shape(exp[k], act[k], f"{where}.{k}")]
    if isinstance(expected, list):
        if not isinstance(actual, list):
            return [f"{where}: expected array"]
        exp_list: list[Any] = expected
        if not exp_list:
            return []
        return [p for i, a in enumerate(actual) for p in _shape(exp_list[0], a, f"{where}[{i}]")]  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    if type(expected) is not type(actual):
        return [f"{where}: {type(expected).__name__} != {type(actual).__name__}"]
    return []


def _floats(value: Any, where: str = "$") -> list[str]:
    if isinstance(value, float):
        return [where]
    if isinstance(value, dict):
        return [p for k, v in value.items() for p in _floats(v, f"{where}.{k}")]  # pyright: ignore[reportUnknownVariableType]
    if isinstance(value, list):
        return [p for i, v in enumerate(value) for p in _floats(v, f"{where}[{i}]")]  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    return []


def _fixture(name: str) -> Any:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", sorted(PROFILE_ENDPOINTS))
def test_profile_endpoint_matches_fixture_shape(url: str, name: str) -> None:
    response = httpx.get(f"{url}/api/v1/profiles/demo/{PROFILE_ENDPOINTS[name]}", headers=_auth())

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert _shape(_fixture(name), body) == []
    assert _floats(body) == []
    data = body["data"]
    if isinstance(data, list):
        assert data, f"{name} returned no rows from the seeded journal"


@pytest.mark.parametrize("name", ["session", "profiles"])
def test_top_level_endpoints_match_fixtures(url: str, name: str) -> None:
    response = httpx.get(f"{url}/api/v1/{name}", headers=_auth())

    assert response.status_code == 200
    assert _shape(_fixture(name), response.json()) == []


def test_session_lists_only_presented_profiles(url: str) -> None:
    body = httpx.get(f"{url}/api/v1/session", headers=_auth()).json()

    assert body["data"]["profiles"] == ["demo"]
    assert body["data"]["tls"] is False
    assert body["meta"]["server_time"].endswith("Z")


ALL_PATHS = ["session", "profiles", *(f"profiles/demo/{p}" for p in PROFILE_ENDPOINTS.values())]


@pytest.mark.parametrize("path", ALL_PATHS)
def test_unauthenticated_api_is_401_json_not_redirect(url: str, path: str) -> None:
    plain = httpx.get(f"{url}/api/v1/{path}")
    wrong = httpx.get(f"{url}/api/v1/{path}", headers=_auth("dash-token-0123456789-WRONGWRONGW"))

    for response in (plain, wrong):
        assert response.status_code == 401
        assert response.json() == {
            "ok": False,
            "error": {"code": "unauthorized", "message": "unauthorized"},
        }
        assert "location" not in response.headers
        assert "BTC" not in response.text


def test_query_token_authenticates_api_without_redirect(url: str) -> None:
    response = httpx.get(f"{url}/api/v1/session?token={TOKEN}")

    assert response.status_code == 200
    assert "location" not in response.headers


@pytest.mark.parametrize("endpoint", sorted(set(PROFILE_ENDPOINTS.values())))
def test_forbidden_profile_is_indistinguishable_from_unknown(url: str, endpoint: str) -> None:
    forbidden = httpx.get(f"{url}/api/v1/profiles/other/{endpoint}", headers=_auth())
    unknown = httpx.get(f"{url}/api/v1/profiles/nosuch/{endpoint}", headers=_auth())
    own = httpx.get(f"{url}/api/v1/profiles/other/{endpoint}", headers=_auth(OTHER_TOKEN))

    assert forbidden.status_code == unknown.status_code == 404
    assert forbidden.content == unknown.content
    # Profil itu sendiri ada dan terbaca dengan tokennya (candles: 503 karena daemon "other" mati).
    assert own.status_code in {200, 503}
    assert own.status_code != forbidden.status_code


def test_unknown_route_and_bad_params_are_json_errors(url: str) -> None:
    missing = httpx.get(f"{url}/api/v1/profiles/demo/nope", headers=_auth())
    bad_limit = httpx.get(f"{url}/api/v1/profiles/demo/fills?limit=0", headers=_auth())
    bad_cursor = httpx.get(f"{url}/api/v1/profiles/demo/fills?cursor=zzz", headers=_auth())
    bad_state = httpx.get(f"{url}/api/v1/profiles/demo/orders?state=x", headers=_auth())

    assert missing.status_code == 404
    for response in (bad_limit, bad_state):
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "bad_request"
    assert bad_cursor.status_code == 400
    assert bad_cursor.json()["error"]["code"] == "bad_cursor"


def test_cursor_pages_through_fills_without_overlap(url: str) -> None:
    base = f"{url}/api/v1/profiles/demo/fills?limit=1"
    first = httpx.get(base, headers=_auth()).json()
    cursor = first["meta"]["next_cursor"]
    second = httpx.get(f"{base}&cursor={cursor}", headers=_auth()).json()

    assert cursor is not None
    assert first["data"][0]["id"] != second["data"][0]["id"]
    assert second["meta"]["next_cursor"] is None
    assert [f["role"] for f in (first["data"][0], second["data"][0])] == ["close", "entry"]


def test_trade_has_exit_price_and_fees_from_fills(url: str) -> None:
    trade = httpx.get(f"{url}/api/v1/profiles/demo/trades", headers=_auth()).json()["data"][0]

    assert trade["entry_price"] == "100"
    assert trade["exit_price"] == "110"
    assert trade["realized_pnl"] == "0.098"
    assert trade["fees"] == [{"asset": "USDT", "amount": "0.002"}]


def test_decisions_show_each_check_and_filter_by_outcome(url: str) -> None:
    rejected = httpx.get(
        f"{url}/api/v1/profiles/demo/decisions?outcome=rejected", headers=_auth()
    ).json()["data"]

    assert {d["outcome"] for d in rejected} == {"rejected"}
    check = rejected[0]["checks"][0]
    assert check["check"] == "R9"
    assert check["status"] == "failed"  # baris lama tanpa flag: hanya yang tercatat gagal pasti
    assert check["detail"] == "exposure 41% > 40%"


def test_overview_alerts_and_daemon_market_data(url: str) -> None:
    data = httpx.get(f"{url}/api/v1/profiles/demo/overview", headers=_auth()).json()["data"]
    codes = {a["code"] for a in data["alerts"]}

    assert data["daemon"]["running"] is True
    assert data["market_data"]["available"] is True
    assert data["market_data"]["quotes"][0]["bid"] == "101.2"
    assert data["equity"]["value"] == "1045.5"
    assert data["kill_switch"] == {"active": True, "global": None, "venues": {"hl": "kill"}}
    assert {"kill_switch_active", "reconciliation_mismatch", "unbooked_tx_fee"} <= codes


def test_overview_counts_llm_tokens_today_even_when_free(url: str) -> None:
    """Operator 14 Nov: gateway LLM lokal gratis (harga 0) jadi anggaran selalu 0; jumlah
    token dan panggilan hari ini tetap terlihat."""
    data = httpx.get(f"{url}/api/v1/profiles/demo/overview", headers=_auth()).json()["data"]

    assert data["llm"]["calls_today"] == 1
    assert (data["llm"]["input_tokens_today"], data["llm"]["output_tokens_today"]) == (10, 10)


def test_daemon_down_means_unavailable_never_invented(tmp_path: Path) -> None:
    paths = make_profile("solo")
    seed_api(paths)
    calls: list[str] = []
    with serving(("solo",), daemon=DaemonReader(caller=fake_daemon(calls))) as base:
        overview = httpx.get(f"{base}/api/v1/profiles/solo/overview", headers=_auth()).json()
        candles = httpx.get(
            f"{base}/api/v1/profiles/solo/candles?symbol=BTC/USDT&timeframe=1h", headers=_auth()
        )

    assert overview["data"]["market_data"] == {
        "available": False,
        "venue": None,
        "transport": None,
        "quotes": [],
        "reason": "daemon is not running",
    }
    assert "daemon_down" in {a["code"] for a in overview["data"]["alerts"]}
    assert candles.status_code == 503
    assert candles.json()["error"]["code"] == "unavailable"
    assert calls == []  # tidak ada panggilan RPC saat lock profil tidak dipegang


def test_missing_journal_is_503_unavailable_without_paths() -> None:
    paths = make_profile("empty")
    paths.trades_db.unlink()
    with serving(("empty",)) as base:
        response = httpx.get(f"{base}/api/v1/profiles/empty/positions", headers=_auth())

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "unavailable"
    assert str(profile_paths("empty").root) not in response.text


def test_post_to_get_routes_is_405_json(url: str) -> None:
    response = httpx.post(f"{url}/api/v1/session", headers=_auth())

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"
