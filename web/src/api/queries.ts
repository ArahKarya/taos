import { useInfiniteQuery, useQueries, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { usePollInterval } from "../live/LiveProvider";
import { ApiError } from "./client";
import { api } from "./endpoints";
import { qk } from "./keys";
import type { Outcome, Range, TradeState } from "./types";

export { qk };


/** Journal tables change slowly; refresh them on this cadence while the view is open. */
const TABLE_REFRESH_MS = 15_000;

export function useSession() {
  return useQuery({ queryKey: qk.session, queryFn: api.session, staleTime: 60_000 });
}

export function useProfiles() {
  return useQuery({ queryKey: qk.profiles, queryFn: api.profiles, staleTime: 30_000 });
}

export function useOverview(profile: string | null, pollS = 15) {
  const refetchInterval = usePollInterval(pollS);
  return useQuery({
    queryKey: qk.overview(profile ?? ""),
    queryFn: () => api.overview(profile as string),
    enabled: !!profile,
    refetchInterval,
  });
}

export function useOverviews(profiles: readonly string[], pollS = 15) {
  const refetchInterval = usePollInterval(pollS);
  return useQueries({
    queries: profiles.map((profile) => ({
      queryKey: qk.overview(profile),
      queryFn: () => api.overview(profile),
      refetchInterval,
    })),
  });
}

export function useActivity(profiles: readonly string[]) {
  const fills = useQueries({
    queries: profiles.map((profile) => ({
      queryKey: [...qk.fills(profile), "recent"] as const,
      queryFn: () => api.fills(profile, { limit: 10 }),
      refetchInterval: TABLE_REFRESH_MS,
    })),
  });
  const decisions = useQueries({
    queries: profiles.map((profile) => ({
      queryKey: [...qk.decisions(profile, "all"), "recent"] as const,
      queryFn: () => api.decisions(profile, "all", { limit: 10 }),
      refetchInterval: TABLE_REFRESH_MS,
    })),
  });
  return { fills, decisions };
}

export function useEquity(profile: string, range: Range) {
  return useQuery({ queryKey: qk.equity(profile, range), queryFn: () => api.equity(profile, range), refetchInterval: 60_000 });
}

export function usePositions(profile: string) {
  return useQuery({ queryKey: qk.positions(profile), queryFn: () => api.positions(profile, { limit: 200 }), refetchInterval: TABLE_REFRESH_MS });
}

export function useOrders(profile: string, state: "open" | "all" = "open") {
  return useQuery({ queryKey: qk.orders(profile, state), queryFn: () => api.orders(profile, state, { limit: 100 }), refetchInterval: TABLE_REFRESH_MS });
}

export function useFills(profile: string, limit = 20) {
  return useQuery({ queryKey: qk.fills(profile), queryFn: () => api.fills(profile, { limit }), refetchInterval: TABLE_REFRESH_MS });
}

/**
 * 400 bad_cursor: the cursor no longer matches (rows changed, filter changed). Drop the loaded
 * pages and start again from the first page; the caller shows a short notice.
 */
export function useBadCursorReset(key: readonly unknown[], error: unknown): boolean {
  const client = useQueryClient();
  const bad = error instanceof ApiError && error.code === "bad_cursor";
  useEffect(() => {
    if (bad) void client.resetQueries({ queryKey: key, exact: true });
  }, [bad, client, key]);
  return bad;
}

export function useTrades(profile: string, state: TradeState, filters: { symbol?: string; strategy?: string } = {}, limit = 25) {
  return useInfiniteQuery({
    queryKey: qk.trades(profile, state, filters.symbol, filters.strategy),
    queryFn: ({ pageParam }) => api.trades(profile, state, { cursor: pageParam, limit, ...filters }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.nextCursor,
  });
}

export function useDecisions(profile: string, outcome: Outcome | "all", limit = 25) {
  return useInfiniteQuery({
    queryKey: qk.decisions(profile, outcome),
    queryFn: ({ pageParam }) => api.decisions(profile, outcome, { cursor: pageParam, limit }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.nextCursor,
    refetchInterval: TABLE_REFRESH_MS,
  });
}

export function useKillHistory(profile: string, limit = 20) {
  return useInfiniteQuery({
    queryKey: qk.kill(profile),
    queryFn: ({ pageParam }) => api.killSwitch(profile, { cursor: pageParam, limit }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.nextCursor,
    refetchInterval: 30_000,
  });
}

export function useRisk(profile: string) {
  return useQuery({ queryKey: qk.risk(profile), queryFn: () => api.risk(profile), refetchInterval: 30_000 });
}

export function useJobs(profile: string) {
  return useQuery({ queryKey: qk.jobs(profile), queryFn: () => api.jobs(profile, { limit: 200 }), refetchInterval: 30_000 });
}

export function usePipeline(profile: string) {
  return useQuery({ queryKey: qk.pipeline(profile), queryFn: () => api.pipeline(profile, { limit: 10 }), refetchInterval: 30_000 });
}

export function useLlmCosts(profile: string, range: Range) {
  return useQuery({ queryKey: qk.llm(profile, range), queryFn: () => api.llmCosts(profile, range), refetchInterval: 60_000 });
}

export function useStrategies(profile: string) {
  return useQuery({ queryKey: qk.strategies(profile), queryFn: () => api.strategies(profile, { limit: 200 }), staleTime: 60_000 });
}

export const CANDLE_BACKOFF_MS = 15_000;

export function useCandles(profile: string, symbol: string | null, timeframe: string) {
  return useQuery({
    queryKey: qk.candles(profile, symbol ?? "", timeframe),
    queryFn: () => api.candles(profile, symbol as string, timeframe),
    enabled: !!symbol,
    // 503 = daemon down or the dashboard's 15 s backoff after a daemon failure; 400 = symbol not
    // allowed. Neither improves with immediate retries: show the state, ask again after 15 s.
    refetchInterval: (query) => (query.state.error instanceof ApiError && query.state.error.status === 503 ? CANDLE_BACKOFF_MS : 30_000),
    retry: (count: number, error: Error) => !(error instanceof ApiError && (error.status === 503 || error.status === 400)) && count < 2,
  });
}

export function clearAll(client: QueryClient): void {
  client.clear();
}
