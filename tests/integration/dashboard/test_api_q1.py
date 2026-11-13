"""Q1 (B64) `GET /profiles/{p}/strategies/{name}/significance`: fixture, isolasi, cache, harga."""

import hashlib
import json
import shutil
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from taos.config.profile import ProfilePaths, profile_paths
from taos.dashboard import api_significance
from taos.dashboard.daemon import DaemonReader
from taos.eval import significance_cache as sig_cache
from taos.eval.trials import Trial, record_trial
from taos.journal import db
from taos.marketdata.cache import MarketCache
from taos.rpc.client import NoDaemonError
from taos.runtime import profile_lock
from taos.webactions.schema import RATE_LIMITS
from tests.integration.dashboard.seed import TOKEN, make_profile
from tests.integration.dashboard.test_api import _floats, _shape  # pyright: ignore[reportPrivateUsage]
from tests.integration.dashboard.test_server import OTHER_TOKEN, serving
from tests.integration.sigseed import (
    HOUR,
    NOW,
    alternating,
    seed_candles,
    seed_trades,
    spaced,
    start_for,
    write_skill,
)

FIXTURE = Path(__file__).parents[2] / "fixtures" / "ui_api" / "q1" / "strategy_significance.json"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PATH = "strategies/momentum/significance"
CANDLES = 102
SECOND_TOKEN = "second-token-abcdefghijklmnopqr"
SIGNIFICANCE_READS = RATE_LIMITS["significance_read"][0]


def _profile(name: str, *, trades: int, token: str = TOKEN, candles: bool = True) -> ProfilePaths:
    paths = make_profile(name, token=token)
    write_skill(paths)
    closes = alternating(CANDLES)
    if candles:
        seed_candles(paths, closes, start=start_for(CANDLES))
    seed_trades(paths, closes, spaced(trades), start=start_for(CANDLES))
    db.open_database(paths.state_db, "state").close()
    return paths


class _Daemon:
    """Stand-in RPC `candles`: halaman dari deret yang sama, mengikuti `end` seperti daemon."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def __call__(self, _path: object, method: str, params: dict[str, object],
                 **_kw: object) -> dict[str, Any]:  # fmt: skip
        self.calls.append({"method": method, **params})
        end = datetime.fromisoformat(str(params.get("end", NOW.isoformat())))
        start = start_for(CANDLES)
        rows = [(start + HOUR * i, c) for i, c in enumerate(alternating(CANDLES))]
        page = [(at, c) for at, c in rows if at + HOUR <= end][-int(str(params["limit"])) :]
        return {"candles": [{"open_time": at.isoformat(), "close": str(c)} for at, c in page]}


@pytest.fixture(autouse=True)
def _fresh_cache() -> Iterator[None]:
    api_significance.clear_cache()
    yield
    api_significance.clear_cache()


@pytest.fixture
def daemon() -> _Daemon:
    return _Daemon()


@pytest.fixture
def demo() -> Iterator[ProfilePaths]:
    paths = _profile("demo", trades=25)
    with profile_lock(paths):
        yield paths


@pytest.fixture
def url(demo: ProfilePaths, daemon: _Daemon) -> Iterator[str]:
    _profile("second", trades=21, token=SECOND_TOKEN)
    _profile("other", trades=25, token=OTHER_TOKEN)
    with serving(("demo", "second", "other"), daemon=DaemonReader(caller=daemon)) as base:
        yield base


def _get(url: str, profile: str = "demo", path: str = PATH, token: str = TOKEN) -> httpx.Response:
    auth = {"Authorization": f"Bearer {token}"}
    return httpx.get(f"{url}/api/v1/profiles/{profile}/{path}", headers=auth)


def test_matches_the_fixture_shape(url: str) -> None:
    response = _get(url)

    assert response.status_code == 200, response.text
    body = response.json()
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert _shape(fixture, body) == []
    assert _floats(body) == []
    data = body["data"]
    assert data["all"]["status"] == "strong"
    assert data["all"]["trades"] == data["recent"]["trades"] == 25
    assert data["trials"] == 1
    assert data["computed_at"] == "2026-11-11T05:00:00Z"


def test_unknown_strategy_is_the_strategy_not_found(url: str) -> None:
    missing = _get(url, path="strategies/nope/significance")
    detail = _get(url, path="strategies/nope")
    bad = _get(url, path="strategies/..%2Fetc/significance")

    assert missing.status_code == detail.status_code == 404
    assert missing.content == detail.content
    assert bad.status_code == 404


def test_forbidden_profile_is_identical_to_unknown(url: str) -> None:
    other = _get(url, "other")
    unknown = _get(url, "nope")

    assert other.status_code == unknown.status_code == 404
    assert other.content == unknown.content


def test_unauthenticated_is_401_and_writes_are_405(url: str) -> None:
    assert httpx.get(f"{url}/api/v1/profiles/demo/{PATH}").status_code == 401
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        response = httpx.request(method, f"{url}/api/v1/profiles/demo/{PATH}", headers=AUTH,
                                 json={})  # fmt: skip
        assert response.status_code == 405


def test_each_profile_gets_its_own_result(url: str, demo: ProfilePaths) -> None:
    """Nama strategi sama di dua profil: hasil (dan cache) tidak pernah tertukar.

    Profil kedua = salinan journal demo tanpa 4 trade tertua: trade tertutup terakhir dan jumlah
    percobaan SAMA, jadi hanya profil di kunci cache yang membedakan keduanya."""
    second_paths = profile_paths("second")
    shutil.copyfile(demo.trades_db, second_paths.trades_db)
    conn = db.open_database(second_paths.trades_db, "trades")
    try:
        with db.transaction(conn):
            conn.execute("DELETE FROM trades WHERE id IN (SELECT id FROM trades"
                         " ORDER BY closed_at LIMIT 4)")  # fmt: skip
    finally:
        conn.close()
    first = _get(url).json()["data"]
    second = _get(url, "second", token=SECOND_TOKEN).json()["data"]
    again = _get(url).json()["data"]

    assert first["all"]["trades"] == again["all"]["trades"] == 25
    assert second["all"]["trades"] == 21
    assert _get(url, "second").status_code == 404  # token demo tidak melihat profil second


def test_cache_key_includes_the_trial_count(url: str, demo: ProfilePaths) -> None:
    assert _get(url).json()["data"]["trials"] == 1
    conn = db.open_database(demo.state_db, "state")
    try:
        record_trial(conn, Trial("momentum", "b" * 64, "", 4, "run", "cli", "x/y"), now=NOW)
    finally:
        conn.close()

    data = _get(url).json()["data"]

    assert data["trials"] == 4
    assert data["all"]["trials"] == 4


def _count_computes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    real = api_significance._compute  # pyright: ignore[reportPrivateUsage]

    def counting(*args: Any, **kwargs: Any) -> Any:
        calls.append("x")
        return real(*args, **kwargs)

    monkeypatch.setattr(api_significance, "_compute", counting)
    return calls


def test_cache_serves_repeat_reads_without_recomputing(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _count_computes(monkeypatch)

    first, second = _get(url).json()["data"], _get(url).json()["data"]

    assert first == second
    assert calls == ["x"]


def test_locked_cache_falls_back_to_daemon_candles(url: str, demo: ProfilePaths,
                                                    daemon: _Daemon) -> None:  # fmt: skip
    writer = MarketCache.open(demo.market_db)  # pemegang tulis di proses ini = cache "terkunci"
    try:
        data = _get(url).json()["data"]
    finally:
        writer.close()

    assert data["all"]["trades"] == 25
    assert data["all"]["excluded"] == 0
    assert daemon.calls
    assert all(c["method"] == "candles" for c in daemon.calls)


def test_without_any_prices_trades_are_excluded_and_cached_only_briefly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review M4: hasil tak lengkap tidak dihitung ulang di tiap permintaan, tetapi hanya
    disimpan sebentar (harga bisa tersedia lagi)."""

    def down(*_a: object, **_kw: object) -> dict[str, Any]:
        raise NoDaemonError("no daemon socket")

    calls = _count_computes(monkeypatch)
    clock = [1000.0]
    monkeypatch.setattr(sig_cache, "_monotonic", lambda: clock[0])
    nocandles = _profile("third", trades=25, candles=False)
    with serving(("third",), daemon=DaemonReader(caller=down)) as base:
        data = _get(base, "third").json()["data"]
        again = _get(base, "third").json()["data"]
        clock[0] += sig_cache.INCOMPLETE_TTL_S + 1
        _get(base, "third")
    assert data == again
    assert data["all"]["excluded"] == 25
    assert any("unavailable" in n for n in data["all"]["notes"])
    assert calls == ["x", "x"]
    assert nocandles.market_db.exists() is False


def test_significance_reads_are_rate_limited_per_peer(url: str) -> None:
    codes = [_get(url).status_code for _ in range(SIGNIFICANCE_READS + 1)]

    assert codes[:SIGNIFICANCE_READS] == [200] * SIGNIFICANCE_READS
    assert codes[-1] == 429
    assert _get(url, path="strategies/momentum").status_code == 200  # route lain tidak terkena


def _digest(paths: ProfilePaths) -> dict[str, str]:
    files = [paths.trades_db, paths.state_db, paths.market_db]
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}


def test_reading_changes_no_file(url: str, demo: ProfilePaths) -> None:
    before = _digest(demo)

    assert _get(url).status_code == 200

    assert _digest(demo) == before
