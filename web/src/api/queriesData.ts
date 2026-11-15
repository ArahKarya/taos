import { useQuery } from "@tanstack/react-query";
import { ApiError } from "./client";
import { apiData } from "./endpointsData";

/** 400/403/404/503 are answers (bad input, no access, older server, data folder unreadable): never retried. */
const retry = (count: number, error: Error) => !(error instanceof ApiError && [400, 403, 404, 503].includes(error.status)) && count < 2;

export const qkData = {
  coverage: (p: string) => ["data", "coverage", p] as const,
};

/** The hub grows by a few candles every 15 min: one read a minute is plenty. */
export function useDataCoverage(profile: string) {
  return useQuery({ queryKey: qkData.coverage(profile), queryFn: () => apiData.coverage(profile), refetchInterval: 60_000, retry });
}
