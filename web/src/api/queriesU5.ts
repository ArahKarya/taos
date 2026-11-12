import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { ApiError } from "./client";
import { apiU5, type PromotionQuery } from "./endpointsU5";

const retry = (count: number, error: Error) => !(error instanceof ApiError && [400, 403, 404, 503].includes(error.status)) && count < 2;

export const qkU5 = {
  all: (p: string) => ["u5", p] as const,
  promotion: (p: string, q: PromotionQuery) => ["u5", p, "promotion", q.paper ?? "", q.script ?? "", q.baselines ? "b" : ""] as const,
  history: (p: string) => ["u5", p, "history"] as const,
};

/** The server caches 10 s; refresh fast while a stage is active so its phase follows the daemon. */
export function usePromotion(profile: string, q: PromotionQuery = {}) {
  return useQuery({
    queryKey: qkU5.promotion(profile, q),
    queryFn: () => apiU5.promotion(profile, q),
    refetchInterval: (query) => (query.state.data?.data.stage ? 10_000 : 30_000),
    retry,
  });
}

export function usePromotionHistory(profile: string) {
  return useInfiniteQuery({
    queryKey: qkU5.history(profile),
    queryFn: ({ pageParam }) => apiU5.history(profile, { cursor: pageParam, limit: 20 }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.nextCursor,
    retry,
  });
}
