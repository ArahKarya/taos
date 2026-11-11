"""Handler `market_scan`: deterministik, tanpa LLM — perubahan harga dan RSI atas allowlist.

Membaca candle lewat pembaca pasar runtime (feed lokal + cache); tidak pernah menyentuh OMS,
akun, atau venue. Hasil diurutkan menurut |perubahan| terbesar; `top` dipakai analis (`pick`).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from taos.domain.types import Candle
from taos.marketdata.indicators import rsi
from taos.pipeline.handlers import TaskFailed
from taos.pipeline.model import Claim
from taos.pipeline.payloads import MARKET_SCAN, PayloadError, ScanPayload, parse_payload

RSI_PERIOD = 14
_HUNDRED = Decimal(100)
_CENT = Decimal("0.01")


class CandleReader(Protocol):
    def candles(self, symbol: str, timeframe: str, limit: int) -> list[Candle]: ...


@dataclass(frozen=True)
class ScanRow:
    symbol: str
    close: Decimal
    change_pct: Decimal
    rsi: Decimal | None

    def as_json(self) -> dict[str, object]:
        return {
            "symbol": self.symbol,
            "close": format(self.close.normalize(), "f"),
            "change_pct": format(self.change_pct, "f"),
            "rsi": format(self.rsi, "f") if self.rsi is not None else None,
        }


@dataclass(frozen=True)
class MarketScan:
    market: CandleReader
    allowlist: tuple[str, ...]
    kind: str = MARKET_SCAN
    uses_llm: bool = False
    toolsets: tuple[str, ...] = ("market",)

    def run(self, claim: Claim) -> Mapping[str, object]:
        try:
            payload = parse_payload(ScanPayload, MARKET_SCAN, dict(claim.payload))
        except PayloadError as exc:
            raise TaskFailed(str(exc), permanent=True) from None
        symbols = self._symbols(payload)
        rows: list[ScanRow] = []
        skipped: list[str] = []
        for symbol in symbols:
            row = self._row(symbol, payload)
            if row is None:
                skipped.append(symbol)
            else:
                rows.append(row)
        if not rows:
            raise TaskFailed(f"no candles for any of {', '.join(symbols)}")
        rows.sort(key=lambda r: (-abs(r.change_pct), r.symbol))
        return {
            "timeframe": payload.timeframe,
            "lookback": payload.lookback,
            "ranked": [r.as_json() for r in rows],
            "top": [r.symbol for r in rows[: payload.top]],
            "skipped": skipped,
        }

    def _symbols(self, payload: ScanPayload) -> tuple[str, ...]:
        if not payload.symbols:
            if not self.allowlist:
                raise TaskFailed("the allowlist is empty", permanent=True)
            return self.allowlist
        outside = [s for s in payload.symbols if s not in self.allowlist]
        if outside:
            raise TaskFailed(f"not on the allowlist: {', '.join(outside)}", permanent=True)
        return payload.symbols

    def _row(self, symbol: str, payload: ScanPayload) -> ScanRow | None:
        try:
            candles = self.market.candles(symbol, payload.timeframe, payload.lookback + RSI_PERIOD)
        except Exception:
            return None  # satu simbol tanpa data tidak menggagalkan seluruh pindaian
        closes = [c.close for c in candles if c.closed]
        if len(closes) <= payload.lookback or closes[-payload.lookback - 1] <= 0:
            return None
        start, last = closes[-payload.lookback - 1], closes[-1]
        change = ((last - start) / start * _HUNDRED).quantize(_CENT)
        series = rsi(closes, RSI_PERIOD) if len(closes) > RSI_PERIOD else []
        strength = series[-1].quantize(_CENT) if series else None
        return ScanRow(symbol, last, change, strength)
