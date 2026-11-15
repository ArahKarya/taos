"""Sumber palsu untuk uji sinkronisasi: arsip dan REST dari dict, jam tetap. Tanpa jaringan."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from taos.datahub.errors import ArchiveError, ArchiveNotFoundError, ChecksumError
from taos.datahub.names import from_ms, to_ms
from taos.domain.types import Candle
from taos.marketdata.source import MarketDataError, RateLimitedError, timeframe_delta

HOUR_MS = 3_600_000
NOW = datetime(2024, 3, 10, 12, 30, tzinfo=UTC)


def hour_csv(
    start_ms: int, count: int, *, skip: frozenset[int] = frozenset(), micro: bool = False
) -> bytes:
    lines: list[str] = []
    for i in range(count):
        if i in skip:
            continue
        ms = start_ms + i * HOUR_MS
        stamp = ms * 1000 if micro else ms
        lines.append(f"{stamp},100.00,102.50,99.50,101.00,12.5,{stamp + HOUR_MS - 1},1,1,1,1,0")
    return ("\n".join(lines) + "\n").encode()


class FakeArchives:
    """`fetch_csv` dari dict {(daily, periode): bytes | Exception}; mencatat semua panggilan."""

    def __init__(self, files: dict[tuple[bool, str], bytes | Exception] | None = None) -> None:
        self.files = files or {}
        self.calls: list[tuple[bool, str]] = []

    def fetch_csv(self, symbol: str, timeframe: str, period: str, *, daily: bool) -> bytes:
        self.calls.append((daily, period))
        found = self.files.get((daily, period))
        if found is None:
            raise ArchiveNotFoundError("archive not found")
        if isinstance(found, Exception):
            raise found
        return found


def bad_checksum() -> ChecksumError:
    return ChecksumError("archive sha256 does not match its checksum file")


def bad_archive() -> ArchiveError:
    return ArchiveError("archive is not a readable zip")


class FakeRest:
    """Sumber REST: seri candle per (simbol, timeframe); `closed` dihitung dari jam `now`."""

    venue = "binance"

    def __init__(self, now: datetime = NOW, *, fail: bool = False) -> None:
        self.now = now
        self.server_now: datetime | None = None  # jam server; bawaan = `now`
        self.ban_status: int | None = None  # 418/429 pada panggilan candles berikutnya
        self.poison: set[int] = set()  # open_ms dengan harga > 8 desimal (tak muat)
        self.fail = fail
        self.series: dict[tuple[str, str], list[int]] = {}
        self.calls: list[tuple[str, str, int | None, int]] = []

    def add(
        self,
        symbol: str,
        timeframe: str,
        first_ms: int,
        last_ms: int,
        *,
        skip: frozenset[int] = frozenset(),
    ) -> None:
        step = to_ms(from_ms(0) + timeframe_delta(timeframe))
        self.series[(symbol, timeframe)] = [
            t for t in range(first_ms, last_ms + 1, step) if t not in skip
        ]

    def server_time(self) -> datetime:
        self.calls.append(("server", "", None, 0))
        return self.server_now or self.now

    def candles(
        self, symbol: str, timeframe: str, since: datetime | None = None, limit: int = 500
    ) -> list[Candle]:
        since_ms = None if since is None else to_ms(since)
        self.calls.append((symbol, timeframe, since_ms, limit))
        if self.ban_status is not None:
            raise RateLimitedError(
                "Binance returned 429", status=self.ban_status, retry_after_s=600
            )
        if self.fail:
            raise MarketDataError("network error: ConnectError", transient=True)
        step = timedelta(milliseconds=to_ms(from_ms(0) + timeframe_delta(timeframe)))
        times = [
            t for t in self.series.get((symbol, timeframe), []) if since_ms is None or t >= since_ms
        ]
        out: list[Candle] = []
        for t in times[:limit]:
            opened = from_ms(t)
            out.append(
                Candle(
                    "binance",
                    symbol,
                    timeframe,
                    opened,
                    Decimal("100"),
                    Decimal("102.5"),
                    Decimal("99.5"),
                    Decimal("101.123456789") if t in self.poison else Decimal("101"),
                    Decimal("12.5"),
                    closed=opened + step <= self.now,
                )
            )
        return out
