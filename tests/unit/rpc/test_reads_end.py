"""Review L1: `end` RPC `candles` di tepi rentang datetime tidak boleh melempar OverflowError."""

from datetime import UTC, datetime, timedelta

import pytest

from taos.rpc.reads import EARLIEST_END, MAX_CANDLES, _end  # pyright: ignore[reportPrivateUsage]

NOW = datetime(2026, 11, 11, 5, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "text",
    ["0001-01-01T00:00:00+01:00", "0001-01-01T00:00:00+00:00", "0001-01-02T00:00:00+00:00"],
)
def test_far_past_end_is_clamped_to_the_earliest_end(text: str) -> None:
    found = _end({"end": text}, NOW)

    assert found == EARLIEST_END
    assert found - timedelta(weeks=1) * (MAX_CANDLES + 1) > datetime.min.replace(tzinfo=UTC)


def test_far_future_end_is_clamped_to_now() -> None:
    assert _end({"end": "9999-12-31T23:59:59-01:00"}, NOW) == NOW


def test_normal_end_is_kept() -> None:
    end = NOW - timedelta(hours=3)

    assert _end({"end": end.isoformat()}, NOW) == end
