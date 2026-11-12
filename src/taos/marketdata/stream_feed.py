"""Feed harga WebSocket dengan fallback REST otomatis (B51, FR-MD-01/05). Drop-in `PriceFeed`.

Aturan (fail-closed):

- Per simbol, stream dianggap **segar** hanya bila klien terhubung dan quote stream terakhir
  berumur (dari `source_ts` bursa) <= `stream_stale_after`.
- Simbol yang stream-nya tidak segar di-poll lewat REST (sumber lama) tiap `poll_interval_s`;
  simbol yang segar tidak memakai REST sama sekali. Peralihan terjadi otomatis dua arah.
- `latest()` memilih quote dengan `source_ts` terbaru di antara REST dan stream yang terhubung;
  quote stream dari koneksi yang putus tidak pernah dipakai. Umur selalu dihitung dari timestamp
  sumber, jadi quote stream basi tidak pernah tampil segar: Risk Engine/guardian tetap menolak.
- Peralihan transport dicatat sekali per episode per simbol.

Stop guardian membuat instans sendiri (koneksi sendiri, FR-MD-05): satu koneksi macet tidak
membutakan agent dan guardian sekaligus.
"""

import logging
import threading
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta

from taos.domain.types import PriceQuote
from taos.marketdata.feed import PriceFeed, QuoteSource
from taos.marketdata.stream_client import Connector, StreamClient, StreamSettings, default_connector
from taos.marketdata.stream_codecs import MAX_FUTURE_SKEW, StreamCodec

_log = logging.getLogger("taos.marketdata")
WEBSOCKET = "websocket"
REST = "rest"


def _utcnow() -> datetime:
    return datetime.now(UTC)


class StreamingPriceFeed(PriceFeed):
    def __init__(  # noqa: PLR0913 - keyword-only, injeksi test
        self,
        source: QuoteSource,
        symbols: Iterable[str],
        codec: StreamCodec,
        *,
        name: str,
        stream_stale_after: timedelta,
        poll_interval_s: float = 2.0,
        stale_alert_after: timedelta = timedelta(seconds=120),
        clock: Callable[[], datetime] = _utcnow,
        settings: StreamSettings | None = None,
        connector: Connector = default_connector,
    ) -> None:
        super().__init__(source, symbols, poll_interval_s=poll_interval_s,
                         stale_alert_after=stale_alert_after, clock=clock)  # fmt: skip
        self._name = name
        self._stream_after = stream_stale_after
        self._stream_lock = threading.Lock()
        self._stream: dict[str, PriceQuote] = {}
        self._modes = dict.fromkeys(self._symbols, REST)
        self.client = StreamClient(codec, self._on_stream, name=name, settings=settings,
                                   connector=connector, clock=clock,
                                   on_disconnect=self._drop_stream)  # fmt: skip

    # --- QuoteFeed -----------------------------------------------------------------------------

    def latest(self, symbol: str) -> PriceQuote | None:
        stream = self._stream_quote(symbol)
        if stream is not None and stream.age(self._clock()) < -MAX_FUTURE_SKEW:
            stream = None  # bertanggal masa depan: jangan sampai mengalahkan REST di sini (H1)
        candidates = [q for q in (stream, super().latest(symbol)) if q is not None]
        return max(candidates, key=lambda q: q.source_ts, default=None)

    def is_stale(self, symbol: str, max_age: timedelta) -> bool:
        quote = self.latest(symbol)
        if quote is None:
            return True
        age = quote.age(self._clock())
        # Umur negatif di luar toleransi = jam sumber tidak dipercaya, bukan "sangat segar" (H1).
        return age > max_age or age < -MAX_FUTURE_SKEW

    def stream_fresh(self, symbol: str) -> bool:
        quote = self._stream_quote(symbol)
        if quote is None:
            return False
        return -MAX_FUTURE_SKEW <= quote.age(self._clock()) <= self._stream_after

    # --- siklus hidup --------------------------------------------------------------------------

    def start(self) -> None:
        self.client.start()
        super().start()

    def stop(self, timeout: float = 5.0) -> None:
        super().stop(timeout)
        self.client.stop(timeout)

    def poll_once(self) -> None:
        self._track_modes()
        super().poll_once()

    def transport(self) -> str:
        stale = [s for s in self._symbols if not self.stream_fresh(s)]
        if not stale:
            return WEBSOCKET
        if not self.client.connected:
            return f"{REST} (stream down)"
        if len(stale) == len(self._symbols):
            return f"{REST} (stream stale: {', '.join(stale)})"
        return f"{WEBSOCKET}; {REST} for {', '.join(stale)}"

    # --- internal ------------------------------------------------------------------------------

    def _due_symbols(self) -> tuple[str, ...]:
        return tuple(s for s in self._symbols if not self.stream_fresh(s))

    def _on_stream(self, quotes: list[PriceQuote]) -> None:
        with self._stream_lock:
            for quote in quotes:
                if quote.symbol in self._modes:
                    self._stream[quote.symbol] = quote

    def _stream_quote(self, symbol: str) -> PriceQuote | None:
        if not self.client.connected:
            return None  # koneksi putus: quote lama tidak dipakai sama sekali
        with self._stream_lock:
            return self._stream.get(symbol)

    def _drop_stream(self) -> None:
        with self._stream_lock:
            self._stream.clear()

    def _track_modes(self) -> None:
        for symbol in self._symbols:
            mode = WEBSOCKET if self.stream_fresh(symbol) else REST
            previous = self._modes[symbol]
            if mode == previous:
                continue
            self._modes[symbol] = mode
            if mode == WEBSOCKET:
                _log.info("%s feed %s: market data transport %s -> %s", self._name, symbol,
                          previous, mode)  # fmt: skip
            else:
                _log.warning("%s feed %s: market data transport %s -> %s (stream stale or down)",
                             self._name, symbol, previous, mode)  # fmt: skip
