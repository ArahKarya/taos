"""Feed harga agent/risk dan stop guardian sesuai `marketdata.transport` (B51, FR-MD-05).

`rest` (bawaan): dua `PriceFeed` polling seperti sebelumnya. `websocket`: dua `StreamingPriceFeed`
dengan koneksi stream masing-masing dan fallback REST ke sumber yang sama; bursa tanpa stream
tetap REST dengan satu baris log.
"""

import logging
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta

from taos.config.schema import TaosConfig, VenueConfig
from taos.marketdata.feed import PriceFeed, QuoteSource
from taos.marketdata.stream_codecs import stream_codec
from taos.marketdata.stream_feed import StreamingPriceFeed

_log = logging.getLogger("taos.runtime")
GUARDIAN_POLL_S = 1  # guardian memeriksa harga tiap detik (REST maupun fallback)


def build_feeds(
    config: TaosConfig,
    venue: VenueConfig,
    source: QuoteSource,
    symbols: Iterable[str],
    *,
    clock: Callable[[], datetime],
) -> tuple[PriceFeed, PriceFeed]:
    """(feed agent/risk, feed guardian): dua instans terpisah, tidak pernah berbagi koneksi."""
    marketdata = config.marketdata
    wanted = tuple(symbols)
    interval = marketdata.poll_interval_s
    alert = timedelta(seconds=marketdata.stale_alert_after_s)
    venue_name = str(getattr(source, "venue", ""))
    if marketdata.transport == "websocket":
        url = marketdata.stream_urls.get(venue_name)  # pyright: ignore[reportArgumentType]

        def streaming(name: str, poll_s: float) -> PriceFeed | None:
            # Codec per feed: tiap koneksi punya status jam/urutan sendiri.
            codec = stream_codec(venue_name, wanted, testnet=venue.testnet, url=url)
            if codec is None:
                return None
            return StreamingPriceFeed(
                source, wanted, codec, name=name, poll_interval_s=poll_s,
                stale_alert_after=alert, clock=clock,
                stream_stale_after=timedelta(seconds=marketdata.stream_stale_after_s),
            )  # fmt: skip

        feed, guardian = streaming("agent", interval), streaming("guardian", GUARDIAN_POLL_S)
        if feed is not None and guardian is not None:
            return feed, guardian
        _log.info("marketdata.transport=websocket: no websocket stream for '%s'; using REST",
                  venue_name)  # fmt: skip
    feed = PriceFeed(source, wanted, poll_interval_s=interval, stale_alert_after=alert, clock=clock)
    guardian = PriceFeed(source, wanted, poll_interval_s=GUARDIAN_POLL_S, clock=clock)
    return feed, guardian
