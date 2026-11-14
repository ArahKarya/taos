import { useQuery } from "@tanstack/react-query";
import { ApiError } from "./client";
import { apiReview } from "./endpointsReview";

/** 400/403/404/503 are answers (bad input, no access, older daemon, daemon down): never retried. */
const retry = (count: number, error: Error) => !(error instanceof ApiError && [400, 403, 404, 503].includes(error.status)) && count < 2;

export const qkReview = {
  review: (p: string) => ["review", "trades", p] as const,
  regime: (p: string, tf: string) => ["review", "regime", p, tf] as const,
};

/** Closed trades change slowly (one per cycle): 30 s like the other slow reads. */
export function useTradeReview(profile: string) {
  return useQuery({ queryKey: qkReview.review(profile), queryFn: () => apiReview.tradeReview(profile), refetchInterval: 30_000, retry });
}

/** The server caches 30 s and limits 12 reads/min per address; 60 s keeps well under it. */
export function useRegime(profile: string, timeframe: string) {
  return useQuery({ queryKey: qkReview.regime(profile, timeframe), queryFn: () => apiReview.regime(profile, timeframe), refetchInterval: 60_000, retry });
}
