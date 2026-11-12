import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { ApiError } from "./client";
import { apiU3 } from "./endpointsU3";
import type { BacktestJob } from "./typesU3";

const retry = (count: number, error: Error) => !(error instanceof ApiError && [400, 403, 404, 503].includes(error.status)) && count < 2;

export const qkU3 = {
  backtests: (p: string, strategy: string) => ["u3", "backtests", p, strategy] as const,
  proposals: (p: string) => ["u3", "proposals", p] as const,
  chat: (p: string) => ["u3", "chat", p] as const,
};

export const isActive = (j: BacktestJob) => j.status === "queued" || j.status === "running";

/** Polls fast only while a job is queued or running. `strategy` "" = every job of the profile. */
export function useBacktests(profile: string, strategy: string) {
  return useQuery({
    queryKey: qkU3.backtests(profile, strategy),
    queryFn: () => apiU3.backtests(profile, { strategy: strategy || undefined, limit: 20 }),
    refetchInterval: (q) => (q.state.data?.items.some(isActive) ? 3000 : 30_000),
    retry,
  });
}

export function useMemoryProposals(profile: string) {
  return useQuery({ queryKey: qkU3.proposals(profile), queryFn: () => apiU3.memoryProposals(profile), refetchInterval: 60_000, retry });
}

/** Web chat history is per login: without an identity the server refuses it (403), so don't ask. */
export function useChatTurns(profile: string, enabled = true) {
  return useInfiniteQuery({
    enabled,
    queryKey: qkU3.chat(profile),
    queryFn: ({ pageParam }) => apiU3.chatTurns(profile, { cursor: pageParam, limit: 30 }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.nextCursor,
    refetchInterval: 30_000,
    retry,
  });
}
