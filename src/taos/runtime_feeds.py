"""Feed harga agent/risk dan stop guardian sesuai `marketdata.transport` (B51, FR-MD-05).

`rest` (bawaan): dua `PriceFeed` polling seperti sebelumnya. `websocket`: dua `StreamingPriceFeed`
dengan koneksi stream masing-masing dan fallback REST ke sumber yang sama. Jaringan stream
(mainnet/testnet) diturunkan dari base URL sumber REST itu sendiri, jadi fallback tidak pernah
berpindah ke pasar lain (M2). Bursa tanpa stream, atau REST yang jaringannya tak dikenali tanpa
`stream_urls`, tetap REST dengan satu baris log.
"""

import logging
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta

from taos.config.schema import TaosConfig
from taos.marketdata.feed import PriceFeed, QuoteSource
from taos.marketdata.stream_codecs import StreamCodec, stream_codec
from taos.marketdata.stream_feed import StreamingPriceFeed

_log = logging.getLogger("taos.runtime")
GUARDIAN_POLL_S = 1  # guardian memeriksa harga tiap detik (REST maupun fallback)


def _codec_factory(
    config: TaosConfig, source: QuoteSource, symbols: tuple[str, ...]
) -> Callable[[], StreamCodec | None] | None:
    """Pembuat codec (satu per koneksi), atau None bila profil ini tetap REST."""
    venue = str(getattr(source, "venue", ""))
    rest_url = getattr(source, "base_url", None)
    override = config.marketdata.stream_urls.get(venue)  # pyright: ignore[reportArgumentType]

    def make() -> StreamCodec | None:
        return stream_codec(venue, symbols, rest_base_url=rest_url if isinstance(rest_url, str)
                            else None, url=override)  # fmt: skip

    try:
        probe = make()
    except ValueError as exc:  # mis. dua simbol ke kunci stream yang sama (L5)
        _log.warning("marketdata.transport=websocket: %s; using REST", exc)
        return None
    if probe is None:
        _log.info("marketdata.transport=websocket: no websocket stream for '%s' (REST %s);"
                  " using REST", venue, rest_url)  # fmt: skip
        return None
    return make


def build_feeds(
    config: TaosConfig,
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
    make = _codec_factory(config, source, wanted) if marketdata.transport == "websocket" else None
    codecs = (make(), make()) if make is not None else (None, None)
    agent_codec, guardian_codec = codecs
    if agent_codec is not None and guardian_codec is not None:
        stream_after = timedelta(seconds=marketdata.stream_stale_after_s)
        feed = StreamingPriceFeed(source, wanted, agent_codec, name="agent",
                                  poll_interval_s=interval, stale_alert_after=alert, clock=clock,
                                  stream_stale_after=stream_after)  # fmt: skip
        guardian = StreamingPriceFeed(source, wanted, guardian_codec, name="guardian",
                                      poll_interval_s=GUARDIAN_POLL_S, clock=clock,
                                      stream_stale_after=stream_after)  # fmt: skip
        return feed, guardian
    feed = PriceFeed(source, wanted, poll_interval_s=interval, stale_alert_after=alert, clock=clock)
    guardian = PriceFeed(source, wanted, poll_interval_s=GUARDIAN_POLL_S, clock=clock)
    return feed, guardian
