"""Harga basi berkepanjangan (FR-MD-03) sebagai notice operator, satu per simbol per episode.

Feed sudah menandai simbol basi lebih dari `stale_alert_after_s` (`PriceFeed.stale_symbols`).
Watch ini hanya mengubah peralihan status menjadi notice: satu saat mulai basi, satu saat pulih,
mengikuti pola `ReconciliationWatch` (status di memori, bisa dikembalikan bila commit gagal).
"""

from collections.abc import Callable
from datetime import datetime, timedelta

from taos.gateway.notices import Notice


class PriceFeedWatch:
    def __init__(
        self,
        stale: Callable[[], tuple[str, ...]],
        *,
        alert_after: timedelta,
        started: datetime,
    ) -> None:
        self._stale = stale
        self._after = alert_after
        # Simbol yang belum pernah menerima harga terhitung basi; beri feed waktu sejak start.
        self._grace_until = started + alert_after
        self._alerted: frozenset[str] = frozenset()

    def snapshot(self) -> frozenset[str]:
        return self._alerted

    def restore(self, state: frozenset[str]) -> None:
        self._alerted = state

    def check(self, now: datetime) -> list[Notice]:
        if now < self._grace_until:
            return []
        stale = frozenset(self._stale())
        seconds = int(self._after.total_seconds())
        notices = [
            Notice(
                "errors",
                f"⚠️ Price feed for {symbol} stale for over {seconds} s. New orders for it are"
                " rejected until fresh prices return; check the network/market data source.",
            )
            for symbol in sorted(stale - self._alerted)
        ]
        notices.extend(
            Notice("errors", f"✅ Price feed for {symbol} is fresh again")
            for symbol in sorted(self._alerted - stale)
        )
        self._alerted = stale
        return notices
