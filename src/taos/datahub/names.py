"""Nama aman untuk jalur berkas hub (sumber, simbol, timeframe, bulan) + konversi waktu tanpa float.

Semua yang masuk ke jalur berkas lewat sini, jadi simbol/sumber dari config, CLI, atau RPC tidak
bisa menyelinap keluar dari pohon hub (`..`, `/`, nol-byte).
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from taos.config.datahub_schema import DEFAULT_TIMEFRAMES as DEFAULT_HUB_TIMEFRAMES
from taos.config.profile import taos_home
from taos.datahub.errors import DataHubError
from taos.marketdata.source import TIMEFRAMES, timeframe_delta

SOURCE_BINANCE = "binance"
DEFAULT_TIMEFRAMES: tuple[str, ...] = DEFAULT_HUB_TIMEFRAMES
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_SYMBOL = re.compile(r"[A-Z0-9]{1,20}/[A-Z0-9]{1,20}")
_FS_SYMBOL = re.compile(r"[A-Z0-9]{1,20}-[A-Z0-9]{1,20}")
_SOURCE = re.compile(r"[a-z][a-z0-9_]{0,31}")
_MONTH = re.compile(r"(\d{4})-(\d{2})")
_DECEMBER = 12


def hub_root(home: Path | None = None) -> Path:
    """`TAOS_HOME/data/market`: dibagi semua profil."""
    return (home or taos_home()) / "data" / "market"


def check_symbol(symbol: object) -> str:
    if not isinstance(symbol, str) or not _SYMBOL.fullmatch(symbol):
        raise DataHubError("symbol must look like BASE/QUOTE (A-Z, 0-9)")
    return symbol


def fs_symbol(symbol: str) -> str:
    """`BTC/USDT` -> `BTC-USDT` (aman sebagai nama folder)."""
    return check_symbol(symbol).replace("/", "-")


def from_fs_symbol(name: str) -> str | None:
    return name.replace("-", "/") if _FS_SYMBOL.fullmatch(name) else None


def venue_symbol(symbol: str) -> str:
    """`BTC/USDT` -> `BTCUSDT` (nama di URL Binance)."""
    return check_symbol(symbol).replace("/", "")


def check_source(source: object) -> str:
    if not isinstance(source, str) or not _SOURCE.fullmatch(source):
        raise DataHubError("source must be a short lowercase name")
    return source


def check_timeframe(timeframe: object) -> str:
    if not isinstance(timeframe, str) or timeframe not in TIMEFRAMES:
        raise DataHubError(f"timeframe must be one of {', '.join(TIMEFRAMES)}")
    return timeframe


def to_ms(moment: datetime) -> int:
    """Milidetik epoch UTC, murni integer (tanpa float)."""
    return (moment.astimezone(UTC) - EPOCH) // timedelta(milliseconds=1)


def from_ms(ms: int) -> datetime:
    return EPOCH + timedelta(milliseconds=ms)


def step_ms(timeframe: str) -> int:
    return to_ms(EPOCH + timeframe_delta(check_timeframe(timeframe)))


def iso_z(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def floor_ms(ms: int, step: int) -> int:
    return ms - ms % step


@dataclass(frozen=True, order=True)
class Month:
    year: int
    month: int

    @classmethod
    def of(cls, moment: datetime) -> "Month":
        utc = moment.astimezone(UTC)
        return cls(utc.year, utc.month)

    @classmethod
    def parse(cls, key: str) -> "Month":
        found = _MONTH.fullmatch(key)
        if found is None or not 1 <= int(found[2]) <= _DECEMBER or int(found[1]) < 1:
            raise DataHubError("month must look like YYYY-MM")
        return cls(int(found[1]), int(found[2]))

    @property
    def key(self) -> str:
        return f"{self.year:04d}-{self.month:02d}"

    @property
    def start(self) -> datetime:
        return datetime(self.year, self.month, 1, tzinfo=UTC)

    @property
    def following(self) -> "Month":
        if self.month == _DECEMBER:
            return Month(self.year + 1, 1)
        return Month(self.year, self.month + 1)

    @property
    def end(self) -> datetime:
        return self.following.start

    def span(self) -> tuple[int, int]:
        """[mulai, akhir) dalam ms epoch."""
        return to_ms(self.start), to_ms(self.end)


def months_between(first: Month, last: Month) -> list[Month]:
    found: list[Month] = []
    cursor = first
    while cursor <= last:
        found.append(cursor)
        cursor = cursor.following
    return found
