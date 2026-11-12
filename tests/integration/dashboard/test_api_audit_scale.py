"""Feed audit di journal besar (review U2 M5): halaman terbatas waktunya walau episode mismatch
sangat panjang dan risk_decisions besar; awal episode tetap benar."""

import time
from collections.abc import Iterator
from datetime import timedelta

import httpx
import pytest

from taos.config.profile import ProfilePaths
from taos.dashboard import api_audit
from taos.dashboard.daemon import DaemonReader
from taos.journal import db
from tests.integration.dashboard.api_seed import fake_daemon
from tests.integration.dashboard.seed import FIXED_NOW, TOKEN, make_profile
from tests.integration.dashboard.test_server import serving

AUTH = {"Authorization": f"Bearer {TOKEN}"}
STREAK = 40_000
DECISIONS = 30_000


def _at(seconds: int) -> str:
    return (FIXED_NOW - timedelta(seconds=seconds)).isoformat()


def _seed(paths: ProfilePaths) -> None:
    conn = db.open_database(paths.trades_db, "trades")
    try:
        with db.transaction(conn):
            rows = [("ok-old", "paper", "ok", _at(STREAK + 100))]
            rows += [("ep1", "paper", "mismatch", _at(STREAK + 50))]  # episode 1: satu baris
            rows += [("ok-mid", "paper", "ok", _at(STREAK + 10))]
            # Episode 2: mismatch panjang tanpa jeda (pindai per baris = lambat).
            rows += [(f"m{i}", "paper", "mismatch" if i % 3 else "error", _at(STREAK - i))
                     for i in range(STREAK)]  # fmt: skip
            rows += [(f"hl{i}", "hl", "ok", _at(STREAK - i)) for i in range(0, STREAK, 4)]
            conn.executemany("INSERT INTO reconciliations VALUES (?, ?, ?, '[]', '[]', ?)", rows)
            conn.execute(
                "INSERT INTO order_intents (id, venue, symbol, side, type, qty, origin,"
                " session_id, message_id, created_at) VALUES ('i', 'paper', 'BTC/USDT', 'buy',"
                " 'market', '0.01', 'agent', 's', 'm', ?)",
                (_at(DECISIONS + 10),),
            )
            conn.executemany(
                "INSERT INTO risk_decisions VALUES (?, 'i', 'approved', NULL, NULL, '[]', ?, ?)",
                [(f"d{i}", f"hash{i // 10_000}", _at(DECISIONS - i)) for i in range(DECISIONS)],
            )
    finally:
        conn.close()


@pytest.fixture
def url() -> Iterator[str]:
    paths = make_profile("demo")
    _seed(paths)
    with serving(("demo",), daemon=DaemonReader(caller=fake_daemon())) as base:
        yield base


def _page(url: str, **params: str) -> tuple[dict[str, object], float]:
    started = time.perf_counter()
    response = httpx.get(f"{url}/api/v1/profiles/demo/audit", headers=AUTH, params=params,
                         timeout=30)  # fmt: skip
    return response.json(), time.perf_counter() - started


def test_long_mismatch_streak_and_many_decisions_stay_fast(url: str) -> None:
    _page(url, limit="1")  # pemanasan cache halaman SQLite
    body, first = _page(url, kind="reconciliation", limit="50")
    data = body["data"]
    assert isinstance(data, list)
    assert [i["ref"]["id"] for i in data] == ["m0", "ep1"]  # awal episode saja, terbaru dulu
    everything, mixed = _page(url, limit="50")
    configs = [i for i in everything["data"] if i["kind"] == "risk_config"]  # type: ignore[union-attr]

    assert first < 0.5, first
    assert mixed < 0.5, mixed
    assert [c["fields"]["config_hash"] for c in configs] == ["hash2", "hash1", "hash0"]


def test_reconciliation_pages_with_cursor(url: str) -> None:
    first, _ = _page(url, kind="reconciliation", limit="1")
    second, elapsed = _page(url, kind="reconciliation", limit="1",
                            cursor=str(first["meta"]["next_cursor"]))  # type: ignore[index]  # fmt: skip

    assert [i["ref"]["id"] for i in first["data"]] == ["m0"]  # type: ignore[union-attr]
    assert [i["ref"]["id"] for i in second["data"]] == ["ep1"]  # type: ignore[union-attr]
    assert second["meta"]["next_cursor"] is None  # type: ignore[index]
    assert elapsed < 0.5


def test_risk_config_first_seen_is_cached_per_data_version(url: str) -> None:
    api_audit.CONFIG_CACHE.clear()
    _page(url, kind="risk_config")
    assert len(api_audit.CONFIG_CACHE) == 1
    _page(url, kind="risk_config")

    assert len(api_audit.CONFIG_CACHE) == 1
