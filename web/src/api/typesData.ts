/** Data Hub coverage (`GET data/coverage`); counts and bytes are JSON integers. */
export interface DataSeries {
  source: string;
  symbol: string;
  timeframe: string;
  from: string | null;
  to: string | null;
  candles: number;
  expected: number;
  missing: number;
  gaps: number;
  months: number;
  bytes: number;
  updated_at: string | null;
}

export interface DataTotals {
  series: number;
  candles: number;
  missing: number;
  bytes: number;
}

export interface DataCoverage {
  root_ready: boolean;
  series: DataSeries[];
  totals: DataTotals;
}
