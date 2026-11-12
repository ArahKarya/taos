import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { ApiError } from "./client";
import { api } from "./endpoints";
import { apiU2 } from "./endpointsU2";
import type { Outcome } from "./types";

/** Journal-backed lists change slowly; refresh on this cadence while the screen is open. */
const REFRESH_MS = 20_000;

/** 404 (unknown strategy/run) and 503 (state.db missing) do not get better by retrying at once. */
const retry = (count: number, error: Error) => !(error instanceof ApiError && (error.status === 404 || error.status === 503 || error.status === 400)) && count < 2;

export const qkU2 = {
  audit: (p: string, kind: string) => ["u2", "audit", p, kind] as const,
  strategy: (p: string, name: string) => ["u2", "strategy", p, name] as const,
  strategyErrors: (p: string) => ["u2", "strategy-errors", p] as const,
  events: (p: string, strategy?: string) => ["u2", "events", p, strategy ?? ""] as const,
  research: (p: string) => ["u2", "research", p] as const,
  run: (p: string, id: string) => ["u2", "run", p, id] as const,
  sessions: (p: string, origin: string) => ["u2", "sessions", p, origin] as const,
  memory: (p: string) => ["u2", "memory", p] as const,
  stratSignals: (p: string, name: string) => ["u2", "strat-signals", p, name] as const,
  stratTrades: (p: string, name: string) => ["u2", "strat-trades", p, name] as const,
  stratDecisions: (p: string, name: string, outcome: string) => ["u2", "strat-decisions", p, name, outcome] as const,
};

export function useAudit(profile: string, kind: string, limit = 50) {
  return useInfiniteQuery({
    queryKey: qkU2.audit(profile, kind),
    queryFn: ({ pageParam }) => apiU2.audit(profile, { cursor: pageParam, limit, kind: kind || undefined }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.nextCursor,
    refetchInterval: REFRESH_MS,
  });
}

export function useStrategyDetail(profile: string, name: string) {
  return useQuery({ queryKey: qkU2.strategy(profile, name), queryFn: () => apiU2.strategy(profile, name), staleTime: 30_000, retry });
}

export function useStrategyErrors(profile: string) {
  return useQuery({ queryKey: qkU2.strategyErrors(profile), queryFn: () => apiU2.strategyErrors(profile), staleTime: 60_000, retry });
}

export function useStrategySignals(profile: string, name: string) {
  return useQuery({ queryKey: qkU2.stratSignals(profile, name), queryFn: () => api.signals(profile, { strategy: name, limit: 20 }), refetchInterval: REFRESH_MS });
}

export function useStrategyTrades(profile: string, name: string) {
  return useQuery({ queryKey: qkU2.stratTrades(profile, name), queryFn: () => api.trades(profile, "all", { strategy: name, limit: 20 }), refetchInterval: REFRESH_MS });
}

export function useStrategyDecisions(profile: string, name: string, outcome: Outcome | "all" = "all") {
  return useQuery({ queryKey: qkU2.stratDecisions(profile, name, outcome), queryFn: () => api.decisions(profile, outcome, { strategy: name, limit: 20 }), refetchInterval: REFRESH_MS });
}

export function useEvents(profile: string, limit = 50) {
  return useInfiniteQuery({
    queryKey: qkU2.events(profile),
    queryFn: ({ pageParam }) => apiU2.events(profile, { cursor: pageParam, limit }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.nextCursor,
    refetchInterval: 60_000,
    retry,
  });
}

export function useResearch(profile: string) {
  return useQuery({ queryKey: qkU2.research(profile), queryFn: () => apiU2.research(profile), refetchInterval: 30_000, retry });
}

export function usePipelineRun(profile: string, id: string | null) {
  return useQuery({
    queryKey: qkU2.run(profile, id ?? ""),
    queryFn: () => apiU2.pipelineRun(profile, id as string),
    enabled: !!id,
    refetchInterval: 15_000,
    retry,
  });
}

export function useAgentSessions(profile: string, origin: string, limit = 50) {
  return useInfiniteQuery({
    queryKey: qkU2.sessions(profile, origin),
    queryFn: ({ pageParam }) => apiU2.agentSessions(profile, { cursor: pageParam, limit, origin: origin || undefined }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.nextCursor,
    refetchInterval: REFRESH_MS,
    retry,
  });
}

export function useAgentMemory(profile: string) {
  return useQuery({ queryKey: qkU2.memory(profile), queryFn: () => apiU2.agentMemory(profile), refetchInterval: 60_000, retry });
}
