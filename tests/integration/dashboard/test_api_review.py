"""`GET trade-review` dan `GET regime`: tinjauan trade + regime pasar lewat dashboard + daemon.

Bentuk jawaban sama dengan `tests/fixtures/ui_api/review/*.json` (salinan identik di
`web/mock/fixtures/review/`). Keduanya hanya-baca; teks bebas dari journal tidak sampai ke browser.
"""

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from taos.journal import db
from tests.integration.dashboard.actions_env import Rig, rig
from tests.integration.dashboard.test_api import _floats, _shape
from tests.unit.review.seed import add_trade

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "ui_api" / "review"
PLANTED = "PLANTED-RATIONALE-91c2"


def _fixture(name: str) -> Any:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _seed(r: Rig) -> None:
    conn = db.open_database(r.paths.trades_db, "trades")
    try:
        add_trade(conn, opened_min=0, pnl="10", exit_price="110", stop="95")
        add_trade(conn, opened_min=200, pnl="-5", exit_price="95", exit_role="protective_stop",
                  exit_origin="guardian")  # fmt: skip
        add_trade(conn, opened_min=400, name="rsi-bounce", pnl="3", exit_price="103", stop=None)
        conn.execute("UPDATE order_intents SET rationale = ?", (PLANTED,))
    finally:
        conn.close()


def test_trade_review_matches_fixture_and_leaks_no_free_text() -> None:
    with rig() as r:
        _seed(r)
        response = r.get("trade-review")
        body = response.json()
        assert response.status_code == 200, body
        assert _shape(_fixture("trade_review"), body) == []
        assert _floats(body) == []
        assert PLANTED not in response.text
        data = body["data"]
        assert data["count"] == 3
        assert data["summary"]["total_pnl"] == "8"
        assert data["trades"][0]["opened_at"].endswith("Z")
        assert [t["exit_reason"] for t in data["trades"]] == ["close_agent", "stop", "close_agent"]


def test_trade_review_empty_journal() -> None:
    with rig() as r:
        data = r.get("trade-review").json()["data"]
        assert data["count"] == 0
        assert data["trades"] == []
        assert data["by_strategy"] == []
        assert data["summary"]["win_rate_pct"] is None
        assert data["summary"]["worst"] is None


def test_trade_review_limit_is_validated() -> None:
    with rig() as r:
        _seed(r)
        assert len(r.get("trade-review", limit="2").json()["data"]["trades"]) == 2
        assert r.get("trade-review", limit="0").status_code == 400
        assert r.get("trade-review", limit="999").status_code == 400


def test_regime_matches_fixture() -> None:
    with rig() as r:
        response = r.get("regime", timeframe="1h")
        body = response.json()
        assert response.status_code == 200, body
        assert _shape(_fixture("regime"), body) == []
        assert _floats(body) == []
        data = body["data"]
        assert data["timeframe"] == "1h"
        assert [s["symbol"] for s in data["symbols"]] == ["BTC/USDT"]
        assert data["symbols"][0]["allowed"] == []  # candle datar = range = diblokir


def test_regime_rejects_unknown_timeframe_before_asking_the_daemon() -> None:
    with rig() as r:
        response = r.get("regime", timeframe="7m")
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "bad_request"


def test_regime_daemon_down_is_503() -> None:
    with rig() as r:
        (r.paths.root / "rpc-ui.sock").unlink()
        assert r.get("regime").status_code == 503


def test_regime_reads_are_rate_limited_per_peer() -> None:
    from taos.webactions.schema import RATE_LIMITS  # noqa: PLC0415

    limit = RATE_LIMITS["regime_read"][0]
    with rig() as r:
        codes = [r.get("regime").status_code for _ in range(limit + 2)]
        assert codes[:limit] == [200] * limit
        assert 429 in codes[limit:]


def test_regime_is_not_a_write_method_and_ui_socket_exposes_only_reads() -> None:
    from taos.rpc.ui_handlers import UI_METHODS  # noqa: PLC0415

    assert "regime" in UI_METHODS
    assert "trade_review" not in UI_METHODS  # dashboard membaca ledger langsung


@pytest.mark.parametrize("route", ["trade-review", "regime"])
def test_unknown_profile_is_404(route: str) -> None:
    with rig() as r:
        response = r.get(route)
        assert response.status_code == 200
        import httpx  # noqa: PLC0415

        other = httpx.get(f"{r.url}/api/v1/profiles/nope/{route}", timeout=30)
        assert other.status_code == 404


def test_reads_do_not_modify_the_journal() -> None:
    with rig() as r:
        _seed(r)
        r.get("trade-review")
        r.get("regime")
        conn = sqlite3.connect(r.paths.trades_db)
        assert conn.execute("SELECT count(*) FROM trades").fetchone() == (3,)
        conn.close()


def test_regime_does_not_need_the_journal_but_trade_review_does() -> None:
    with rig() as r:
        for name in ("trades.db", "trades.db-wal", "trades.db-shm"):
            (r.paths.root / name).unlink(missing_ok=True)
        assert r.get("regime").status_code == 200
        assert r.get("trade-review").status_code == 503
