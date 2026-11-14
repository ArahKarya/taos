import { get, type Result } from "./client";
import type { Regime, TradeReview } from "./typesReview";

export const REVIEW_LIMIT = 50;
export const REGIME_TIMEFRAMES = ["15m", "1h", "4h", "1d"] as const;

export const apiReview = {
  tradeReview: (profile: string): Promise<Result<TradeReview>> =>
    get<TradeReview>(`/profiles/${encodeURIComponent(profile)}/trade-review`, { limit: REVIEW_LIMIT }),
  regime: (profile: string, timeframe: string): Promise<Result<Regime>> =>
    get<Regime>(`/profiles/${encodeURIComponent(profile)}/regime`, { timeframe }),
};
