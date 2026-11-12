import { useQuery } from "@tanstack/react-query";
import { actionStateKey } from "../actions/ActionsProvider";
import { ApiError } from "./client";
import { apiU3 } from "./endpointsU3";
import type { BacktestJob } from "./typesU3";

const retry = (count: number, error: Error) => !(error instanceof ApiError && [400, 403, 404, 503].includes(error.status)) && count < 2;

export const qkU3 = {
  backtests: (p: string, strategy: string) => ["u3", "backtests", p, strategy] as const,
  limits: (p: string) => ["u3", "backtest-limits", p] as const,
  proposals: (p: string) => ["u3", "proposals", p] as const,
  fees: (p: string) => ["u3", "fees", p] as const,
  chat: (p: string) => ["u3", "chat", p] as const,
  chatState: (p: string) => ["u3", "chat-state", p] as const,
};

export const isActive = (j: BacktestJob) => j.status === "queued" || j.status === "running";

export function useActionState(profile: string) {
  return useQuery({ queryKey: actionStateKey(profile), queryFn: () => apiU3.actionState(profile), refetchInterval: 30_000, retry });
}

/** Polls fast only while a job of this strategy is queued or running. */
export function useBacktests(profile: string, strategy: string) {
  return useQuery({
    queryKey: qkU3.backtests(profile, strategy),
    queryFn: () => apiU3.backtests(profile, { strategy, limit: 20 }),
    refetchInterval: (q) => (q.state.data?.items.some(isActive) ? 2000 : 30_000),
    retry,
  });
}

export function useBacktestLimits(profile: string) {
  return useQuery({ queryKey: qkU3.limits(profile), queryFn: () => apiU3.backtestLimits(profile), staleTime: 5 * 60_000, retry });
}

export function useMemoryProposals(profile: string) {
  return useQuery({ queryKey: qkU3.proposals(profile), queryFn: () => apiU3.memoryProposals(profile), refetchInterval: 60_000, retry });
}

export function useFeesToWaive(profile: string) {
  return useQuery({ queryKey: qkU3.fees(profile), queryFn: () => apiU3.feesToWaive(profile), refetchInterval: 60_000, retry });
}

export function useChatState(profile: string) {
  return useQuery({ queryKey: qkU3.chatState(profile), queryFn: () => apiU3.chatState(profile), refetchInterval: 10_000, retry });
}
