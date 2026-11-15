"""`GET /profiles/{p}/data/coverage`: cakupan hub hanya-baca, tanpa jaringan dan tanpa daemon.

Bentuk jawaban sama dengan `tests/fixtures/ui_api/data/coverage.json` (salinan identik di
`web/mock/fixtures/data/`).
"""

import json
import shutil
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from taos.dashboard import api_data
from taos.datahub.names import Month, hub_root
from taos.datahub.rows import Row
from taos.datahub.store import HubStore
from tests.integration.dashboard.actions_env import Rig, rig
from tests.integration.dashboard.test_api import _floats, _shape
from tests.unit.datahub.helpers import MINUTE_MS, ms_of

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "ui_api" / "data" / "coverage.json"
D = Decimal


@pytest.fixture(autouse=True)
def fresh_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api_data, "CACHE", api_data.CoverageCache(ttl_s=0))


def _seed() -> None:
    rows = [
        Row(ms_of(2024, 1) + i * MINUTE_MS * 5, D(1), D(2), D(1), D(2), D(3))
        for i in range(10)
        if i != 4  # satu celah
    ]
    HubStore(hub_root()).write_month("binance", "BTC/USDT", "5m", Month(2024, 1), rows, seal=None)


def _get(r: Rig) -> Any:
    response = r.get("data/coverage")
    assert response.status_code == 200, response.text
    return response.json()


def test_coverage_matches_the_fixture_shape_and_reports_gaps() -> None:
    with rig() as r:
        _seed()
        body = _get(r)
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        assert _shape(fixture, body) == []
        assert _floats(body) == []
        series = next(s for s in body["data"]["series"] if s["timeframe"] == "5m")
        assert series["symbol"] == "BTC/USDT"
        assert series["candles"] == 9
        assert series["expected"] == 10
        assert series["missing"] == 1
        assert series["gaps"] == 1
        assert series["from"] == "2024-01-01T00:00:00Z"
        assert series["to"] == "2024-01-01T00:45:00Z"
        assert series["bytes"] > 0
        assert series["updated_at"].endswith("Z")
        assert body["data"]["root_ready"] is True
        assert body["data"]["totals"]["candles"] >= 9


def test_missing_hub_root_is_a_clear_not_ready_answer_not_an_error() -> None:
    with rig() as r:
        shutil.rmtree(hub_root().parent)  # `taos init` membuatnya; folder hilang = belum siap
        data = _get(r)["data"]
        assert data["root_ready"] is False
        assert data["series"] == []
        assert data["totals"] == {"series": 0, "candles": 0, "missing": 0, "bytes": 0}


def test_empty_but_ready_hub_lists_the_configured_series_without_data() -> None:
    with rig() as r:
        data = _get(r)["data"]
        assert data["root_ready"] is True
        assert data["series"]
        assert all(s["candles"] == 0 for s in data["series"])


def test_configured_series_without_data_are_listed_empty() -> None:
    with rig() as r:
        _seed()
        configured = [s for s in _get(r)["data"]["series"] if s["candles"] == 0]
        assert configured
        assert all(s["from"] is None and s["updated_at"] is None for s in configured)


def test_coverage_works_without_a_daemon_and_never_touches_the_network() -> None:
    """Tanpa daemon (rig tidak menjalankan RPC UI) dan di bawah penjaga jaringan test: setiap
    koneksi ke host non-loopback menggagalkan test (tests/network_guard.py)."""
    with rig() as r:
        _seed()
        assert _get(r)["data"]["series"]


def test_unknown_profile_is_not_found() -> None:
    with rig() as r:
        import httpx  # noqa: PLC0415

        response = httpx.get(f"{r.url}/api/v1/profiles/nope/data/coverage", timeout=30)
        assert response.status_code == 404
