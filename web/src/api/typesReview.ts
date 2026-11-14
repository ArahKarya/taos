/** Trade review (`GET trade-review`) and market regime (`GET regime`); numbers are decimal strings. */
export interface ReviewExtreme {
  id: string;
  symbol: string;
  strategy: string | null;
  pnl: string;
}

export interface ReviewSummary {
  wins: number;
  losses: number;
  win_rate_pct: string | null;
  total_pnl: string | null;
  expectancy: string | null;
  profit_factor: string | null;
  avg_win: string | null;
  avg_loss: string | null;
  avg_r: string | null;
  avg_hold_s: number | null;
  worst: ReviewExtreme | null;
  best: ReviewExtreme | null;
  max_win_streak: number;
  max_loss_streak: number;
  /** Positive = wins in a row, negative = losses in a row. */
  current_streak: number;
}

export interface ReviewStrategy {
  name: string;
  count: number;
  wins: number;
  win_rate_pct: string;
  total_pnl: string;
  expectancy: string;
}

export interface ReviewTrade {
  id: string;
  symbol: string;
  strategy: string | null;
  side: "long" | "short";
  qty: string;
  entry_price: string | null;
  exit_price: string | null;
  stop: string | null;
  opened_at: string;
  closed_at: string;
  hold_s: number;
  pnl: string;
  r_multiple: string | null;
  exit_reason: string;
}

export interface TradeReview {
  count: number;
  window: number;
  summary: ReviewSummary;
  by_strategy: ReviewStrategy[];
  trades: ReviewTrade[];
}

export interface RegimeSpec {
  trend_ema: number;
  atr_period: number;
  vol_lookback: number;
  er_period: number;
  er_min: string;
  rsi_period: number;
}

export interface RegimeRow {
  symbol: string;
  ok: boolean;
  error: string | null;
  allowed: string[];
  rationale: string | null;
  trend: "up" | "down" | "mixed" | null;
  structure: "trend" | "range" | null;
  close: string | null;
  rsi: string | null;
  atr: string | null;
  atr_pct: string | null;
  atr_rank: string | null;
  er: string | null;
}

export interface Regime {
  timeframe: string;
  short_capable: boolean;
  spec: RegimeSpec;
  symbols: RegimeRow[];
}
