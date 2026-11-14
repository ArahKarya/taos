"""Jawaban daemon untuk `regime` divalidasi ulang di dashboard: hanya angka, kode, sisi."""

import copy
from typing import Any

import pytest

from taos.dashboard.api_review import _clean  # pyright: ignore[reportPrivateUsage]
from taos.dashboard.apijson import ApiError

GOOD: dict[str, Any] = {
    "timeframe": "1h",
    "short_capable": True,
    "spec": {
        "trend_ema": 50, "atr_period": 14, "vol_lookback": 100, "er_period": 14,
        "er_min": "0.3", "rsi_period": 14,
    },
    "symbols": [
        {
            "symbol": "BTC/USDT", "ok": True, "error": None, "allowed": ["long"],
            "rationale": "regime trend EMA50=1 uptrend -> long", "trend": "up",
            "structure": "trend", "close": "1", "rsi": "50", "atr": "1", "atr_pct": "1",
            "atr_rank": "50", "er": "1",
        }
    ],
}  # fmt: skip


def _with(**changes: Any) -> dict[str, Any]:
    row = {**GOOD["symbols"][0], **changes}
    return {**copy.deepcopy(GOOD), "symbols": [row]}


def test_good_reading_passes_through() -> None:
    cleaned: dict[str, Any] = _clean(copy.deepcopy(GOOD), "1h")
    assert cleaned["symbols"][0]["allowed"] == ["long"]


@pytest.mark.parametrize(
    "bad",
    [
        {"close": "<script>alert(1)</script>"},
        {"close": 1.5},
        {"allowed": ["long", "rm -rf"]},
        {"symbol": "BTC/USDT; DROP TABLE"},
        {"symbol": 7},
    ],
)
def test_garbage_from_the_daemon_is_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ApiError) as caught:
        _clean(_with(**bad), "1h")
    assert caught.value.status == 503


def test_free_text_rationale_is_dropped_not_forwarded() -> None:
    cleaned: dict[str, Any] = _clean(_with(rationale="<img src=x onerror=1> secret"), "1h")
    assert cleaned["symbols"][0]["rationale"] is None


def test_timeframe_mismatch_is_refused() -> None:
    with pytest.raises(ApiError):
        _clean(copy.deepcopy(GOOD), "4h")
