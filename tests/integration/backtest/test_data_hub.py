"""Backtest membaca riwayat dari Data Hub bila menutupi rentang; hasil sama dengan jalur API."""

import json
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from taos.datahub.names import Month, hub_root, to_ms
from taos.datahub.rows import Row
from taos.datahub.store import HubStore
from taos.domain.types import Candle
from tests.integration.backtest import scenario as sc
from tests.integration.backtest.test_command import ScenarioSource, _profile, _run


def _fill_hub(candles: list[Candle], *, drop: Callable[[Candle], bool] = lambda _c: False) -> None:
    store = HubStore(hub_root())
    by_month: dict[Month, list[Row]] = {}
    for c in sorted(candles, key=lambda c: c.open_time):
        if not drop(c):
            row = Row(to_ms(c.open_time), c.open, c.high, c.low, c.close, c.volume)
            by_month.setdefault(Month.of(c.open_time), []).append(row)
    for month, rows in by_month.items():
        store.write_month("binance", sc.SYMBOL, "1h", month, rows, seal=None)


def _canon(value: object) -> object:
    """Angka sama, teks beda: DuckDB DECIMAL(38,18) menambah nol di belakang, hub 8 desimal."""
    if isinstance(value, dict):
        return {k: _canon(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_canon(v) for v in value]
    if isinstance(value, str):
        try:
            return Decimal(value).normalize()
        except InvalidOperation:
            return value
    return value


def _payload(out: str) -> object:
    data = json.loads(out)
    data.pop("notes", None)
    return _canon(data)


def test_hub_covers_the_range_so_no_candle_is_fetched_and_the_note_says_so() -> None:
    _profile()
    source = ScenarioSource(sc.stop_case())
    _fill_hub(source.rows)

    code, out = _run(source, as_json=True)

    assert code == 0, out
    assert source.calls == 0
    notes = json.loads(out)["notes"]
    assert any("local Data Hub" in n and "BTC/USDT 1h" in n for n in notes)


def test_results_from_the_hub_equal_results_from_the_api() -> None:
    _profile()
    api_source = ScenarioSource(sc.stop_case())
    _code, via_api = _run(api_source, as_json=True)
    assert api_source.calls > 0
    assert any("exchange public API" in n for n in json.loads(via_api)["notes"])

    hub_source = ScenarioSource(sc.stop_case())
    _fill_hub(hub_source.rows)
    _code, via_hub = _run(hub_source, as_json=True)

    assert _payload(via_hub) == _payload(via_api)


def test_partial_hub_falls_back_to_the_api_path() -> None:
    _profile()
    source = ScenarioSource(sc.stop_case())
    _fill_hub(source.rows, drop=lambda c: c.open_time >= sc.T0 + timedelta(hours=10))  # basi

    code, out = _run(source, as_json=True)

    assert code == 0, out
    assert source.calls > 0
    assert any("exchange public API" in n for n in json.loads(out)["notes"])
