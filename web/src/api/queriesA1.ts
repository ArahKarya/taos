import { useQuery } from "@tanstack/react-query";
import { ApiError } from "./client";
import { apiA1 } from "./endpointsA1";

/** 404/503 mean "older daemon without autopilot": shown as not available, never retried. */
const retry = (count: number, error: Error) => !(error instanceof ApiError && [400, 403, 404, 503].includes(error.status)) && count < 2;

export const qkA1 = {
  autopilot: (p: string) => ["a1", "autopilot", p] as const,
};

/** A cycle is hours apart; 30 s keeps the state chip honest after a halt without hammering. */
export function useAutopilot(profile: string) {
  return useQuery({ queryKey: qkA1.autopilot(profile), queryFn: () => apiA1.autopilot(profile), refetchInterval: 30_000, retry });
}
