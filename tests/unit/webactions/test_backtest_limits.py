"""U3 review M4: job backtest web dibatasi rentang, jumlah candle, dan tempo halaman API publik."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest

from taos.backtest import data
from taos.backtest.data import MAX_PAGES_ENV, PACE_ENV, HistoryLimitError, load_history
from taos.config.profile import init_profile
from taos.domain.types import Candle
from taos.marketdata.cache import MarketCache
from taos.skills.loader import load_strategies
from taos.webactions import backtests, schema
from taos.webactions.backtests import MAX_CANDLES, BacktestJobs, candle_count, child_env
from taos.webactions.schema import ValidationError, validate
from taos.webactions.service import Context, Refused
from taos.webactions.strategy_versions import Version, VersionStore

KEY = "abcdefghijklmnop"
ONE = Decimal(1)
TODAY = date(2026, 11, 12)


@pytest.fixture(autouse=True)
def _today(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(schema, "_today", lambda: TODAY)
    data.page_lane.cache_clear()
    yield
    data.page_lane.cache_clear()


def _code(start: str, end: str) -> str:
    body = {"idempotency_key": KEY, "strategy": "ema", "mode": "run", "from": start, "to": end}
    with pytest.raises(ValidationError) as caught:
        validate("backtest", body, "demo")
    return caught.value.code


def test_span_caps() -> None:
    assert _code("2025-01-01", "2026-01-03") == "span_too_large"  # > 365 hari
    assert _code("2023-01-01", "2023-06-01") == "span_too_large"  # > 3 tahun lalu
    assert _code("2026-11-01", "2026-11-20") == "bad_request"  # masa depan
    assert _code("2026-02-30", "2026-03-10") == "bad_request"  # bukan tanggal
    ok = {"idempotency_key": KEY, "strategy": "ema", "mode": "run",
          "from": "2025-11-13", "to": "2026-11-12"}  # fmt: skip
    assert validate("backtest", ok, "demo").params["from"] == "2025-11-13"


def test_candle_cap_depends_on_timeframe() -> None:
    strategy = load_strategies(init_profile("demo").paths.skills).strategies[0]  # 4h
    year: dict[str, object] = {"from": "2025-11-12", "to": "2026-11-12"}
    minute = replace(strategy, spec=strategy.spec.model_copy(update={"timeframe": "1m"}))

    assert candle_count(strategy, year) < MAX_CANDLES
    assert candle_count(minute, year) > MAX_CANDLES


class _OneVersion(VersionStore):
    def __init__(self, path: Path, content: str) -> None:
        super().__init__(path)
        self._content = content

    def get(self, name: str, version_id: int) -> Version | None:
        return Version(version_id, name, "a" * 64, "staged", "active", len(self._content),
                       self._content, None, None, None, "2026-11-12T00:00:00+00:00")  # fmt: skip


def test_candle_cap_also_applies_to_a_stored_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Integrasi U4b x review M4: versi tersimpan dinilai dari spesifikasinya sendiri (1m di sini,
    berkas profil 4h), dan folder sementara versi itu dihapus saat ditolak."""
    paths = init_profile("demo").paths
    source = (paths.skills / "ema-trend-4h" / "SKILL.md").read_text(encoding="utf-8")
    minute = source.replace("timeframe: 4h", "timeframe: 1m")
    staged: list[str] = []
    real_stage = backtests._stage  # pyright: ignore[reportPrivateUsage]

    def stage(name: str, content: str) -> str:
        staged.append(real_stage(name, content))
        return staged[-1]

    monkeypatch.setattr(backtests, "_stage", stage)
    jobs = BacktestJobs(paths, versions=_OneVersion(tmp_path / "unused.db", minute))
    params: dict[str, object] = {"strategy": "ema-trend-4h", "mode": "run", "version_id": 7,
                                 "from": "2025-11-12", "to": "2026-11-12"}  # fmt: skip

    with pytest.raises(Refused) as caught:
        jobs.start(params, cast("Context", None))

    assert caught.value.result_code == "span_too_large"
    assert len(staged) == 1
    assert not Path(staged[0]).exists()


def test_web_child_env_paces_and_caps_api_pages() -> None:
    env = child_env()

    assert env[PACE_ENV] == "2"
    assert int(env[MAX_PAGES_ENV]) > 0


class _Source:
    venue = "binance"

    def __init__(self) -> None:
        self.calls = 0

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        self.calls += 1
        assert since is not None
        return [
            Candle(
                "binance", symbol, timeframe, since + timedelta(hours=i), ONE, ONE, ONE, ONE, ONE
            )
            for i in range(limit)
        ]


def _load(source: _Source) -> None:
    cache = MarketCache.in_memory()
    try:
        start = datetime(2026, 1, 1, tzinfo=UTC)
        load_history(cache, source, "BTC/USDT", "1h", start=start, end=start + timedelta(days=200))
    finally:
        cache.close()


def test_pages_are_paced_by_the_lane(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    monkeypatch.setenv(PACE_ENV, "1")
    monkeypatch.setattr(data.time, "sleep", waits.append)
    monkeypatch.setattr(data.time, "monotonic", lambda: 1000.0)  # jam beku: tanpa adu waktu
    source = _Source()

    _load(source)

    assert source.calls == 5  # 4800 candle / 1000 per halaman
    assert len(waits) == source.calls - 1  # tiap halaman setelah yang pertama menunggu jalurnya


def test_sabotage_without_env_cli_is_unpaced(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    monkeypatch.delenv(PACE_ENV, raising=False)
    monkeypatch.setattr(data.time, "sleep", waits.append)

    _load(_Source())

    assert waits == []


def test_page_cap_stops_the_child(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(MAX_PAGES_ENV, "2")
    source = _Source()

    with pytest.raises(HistoryLimitError, match="more than 2 API pages"):
        _load(source)
    assert source.calls == 2
