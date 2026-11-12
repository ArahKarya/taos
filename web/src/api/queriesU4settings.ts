import { useQuery } from "@tanstack/react-query";
import { ApiError } from "./client";
import { apiU4 } from "./endpointsU4";

const retry = (count: number, error: Error) => !(error instanceof ApiError && [400, 403, 404, 503].includes(error.status)) && count < 2;

export const qkU4 = {
  settings: (p: string) => ["u4", "settings", p] as const,
  secrets: (p: string) => ["u4", "secrets", p] as const,
};

/**
 * Settings of one profile. Polls every 2 s while `fast` (a daemon restart is being watched),
 * otherwise every 30 s (staged rows and the running hash change on the server's clock).
 */
export function useSettings(profile: string, fast = false) {
  return useQuery({
    queryKey: qkU4.settings(profile),
    queryFn: () => apiU4.settings(profile),
    refetchInterval: fast ? 2000 : 30_000,
    retry: fast ? false : retry,
  });
}

/** Names and set/required flags only: the API never returns values. Not cached beyond the view. */
export function useSecrets(profile: string) {
  return useQuery({ queryKey: qkU4.secrets(profile), queryFn: () => apiU4.secrets(profile), refetchInterval: 60_000, retry, gcTime: 0 });
}
