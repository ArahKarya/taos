import { useQuery } from "@tanstack/react-query";
import { ApiError } from "./client";
import { apiQ1 } from "./endpointsQ1";
import { apiU3 } from "./endpointsU3";

const retry = (count: number, error: Error) => !(error instanceof ApiError && [400, 403, 404, 503].includes(error.status)) && count < 2;

export const qkQ1 = {
  significance: (p: string, name: string) => ["q1", "significance", p, name] as const,
  backtest: (p: string, id: string) => ["q1", "backtest", p, id] as const,
};

/** The server caches per last closed trade; a new trade is minutes apart at best. */
export function useStrategySignificance(profile: string, name: string) {
  return useQuery({ queryKey: qkQ1.significance(profile, name), queryFn: () => apiQ1.significance(profile, name), refetchInterval: 120_000, retry });
}

/** A finished job's result never changes, so it is fetched once and only when shown. */
export function useBacktestResult(profile: string, id: string, enabled: boolean) {
  return useQuery({ queryKey: qkQ1.backtest(profile, id), queryFn: () => apiU3.backtestDetail(profile, id), enabled, staleTime: Infinity, retry });
}
