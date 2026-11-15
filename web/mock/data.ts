/**
 * Data Hub mock (`GET data/coverage`). Shape from mock/fixtures/data (copy of
 * tests/fixtures/ui_api/data). Fixed, invented series; totals are computed from them.
 */
import type { DataCoverage, DataSeries } from "../src/api/typesData";
import { fail, ok, type MockResponse } from "./respond";

const SERIES: readonly DataSeries[] = [
  { source: "binance", symbol: "BTC/USDT", timeframe: "1m", from: "2017-08-17T04:00:00Z", to: "2026-11-15T03:44:00Z", candles: 4799000, expected: 4799040, missing: 40, gaps: 6, months: 112, bytes: 148000000, updated_at: "2026-11-15T03:45:12Z" },
  { source: "binance", symbol: "BTC/USDT", timeframe: "15m", from: "2017-08-17T04:00:00Z", to: "2026-11-15T03:30:00Z", candles: 319936, expected: 319936, missing: 0, gaps: 0, months: 112, bytes: 11000000, updated_at: "2026-11-15T03:45:12Z" },
  { source: "binance", symbol: "BTC/USDT", timeframe: "1d", from: "2017-08-17T00:00:00Z", to: "2026-11-14T00:00:00Z", candles: 3377, expected: 3377, missing: 0, gaps: 0, months: 112, bytes: 2100000, updated_at: "2026-11-15T03:45:12Z" },
  { source: "binance", symbol: "ETH/USDT", timeframe: "1h", from: null, to: null, candles: 0, expected: 0, missing: 0, gaps: 0, months: 0, bytes: 0, updated_at: null },
];

function coverage(empty: boolean): DataCoverage {
  const series = empty ? [] : [...SERIES];
  return {
    root_ready: true,
    series,
    totals: {
      series: series.length,
      candles: series.reduce((n, s) => n + s.candles, 0),
      missing: series.reduce((n, s) => n + s.missing, 0),
      bytes: series.reduce((n, s) => n + s.bytes, 0),
    },
  };
}

/** GET `data/coverage` (null = not this module's route). */
export function read(rest: string, empty: boolean): MockResponse | null {
  if (rest === "data/coverage") return ok(coverage(empty));
  if (rest.startsWith("data/")) return fail(404, "not_found", "not found");
  return null;
}
