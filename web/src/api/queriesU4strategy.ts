import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { ApiError } from "./client";
import { apiU4 } from "./endpointsU4";
import type { Validation } from "./typesU4";

const retry = (count: number, error: Error) => !(error instanceof ApiError && [400, 403, 404, 503].includes(error.status)) && count < 2;

export const qkU4s = {
  source: (p: string, name: string) => ["u4s", "source", p, name] as const,
  versions: (p: string, name: string) => ["u4s", "versions", p, name] as const,
  version: (p: string, name: string, id: number) => ["u4s", "version", p, name, id] as const,
  diff: (p: string, name: string, from: string, to: string) => ["u4s", "diff", p, name, from, to] as const,
  templates: (p: string) => ["u4s", "templates", p] as const,
  /** Everything of one strategy (prefix): refreshed after every strategy action. */
  all: (p: string, name: string) => ["u4s", p, name] as const,
};

/** Keys a strategy action changes: editor reads, U1/U2 list + detail, audit, backtests. */
export function strategyInvalidate(p: string, name: string) {
  return [
    ["u4s", "source", p, name],
    ["u4s", "versions", p, name],
    ["u4s", "diff", p, name],
    ["strategies", p],
    ["u2", "strategy", p, name],
    ["u2", "audit", p],
  ] as const;
}

export function useSource(p: string, name: string) {
  return useQuery({ queryKey: qkU4s.source(p, name), queryFn: () => apiU4.source(p, name), staleTime: 10_000, retry, refetchOnWindowFocus: false });
}

export function useVersions(p: string, name: string) {
  return useQuery({ queryKey: qkU4s.versions(p, name), queryFn: () => apiU4.versions(p, name), staleTime: 10_000, retry });
}

export function useVersion(p: string, name: string, id: number | null) {
  return useQuery({ queryKey: qkU4s.version(p, name, id ?? -1), queryFn: () => apiU4.version(p, name, id as number), enabled: id !== null, staleTime: Infinity, retry });
}

export function useDiff(p: string, name: string, from: string, to: string | null) {
  return useQuery({ queryKey: qkU4s.diff(p, name, from, to ?? ""), queryFn: () => apiU4.diff(p, name, from, to as string), enabled: to !== null, retry, placeholderData: keepPreviousData });
}

export function useTemplates(p: string) {
  return useQuery({ queryKey: qkU4s.templates(p), queryFn: () => apiU4.templates(p), staleTime: 300_000, retry });
}

export type ValidationState =
  | { s: "idle" }
  | { s: "checking"; last: Validation | null }
  | { s: "done"; v: Validation }
  | { s: "error"; error: ApiError };

export const VALIDATE_DEBOUNCE_MS = 400;

/**
 * Live validation: waits `VALIDATE_DEBOUNCE_MS` after the last keystroke, aborts the previous
 * request, and keeps showing the last answer while the next one runs (no flicker).
 */
export function useLiveValidation(p: string, name: string | undefined, content: string | null): ValidationState {
  const [state, setState] = useState<ValidationState>({ s: "idle" });
  useEffect(() => {
    if (content === null) return undefined;
    const ctrl = new AbortController();
    const timer = setTimeout(() => {
      setState((cur) => ({ s: "checking", last: cur.s === "done" ? cur.v : cur.s === "checking" ? cur.last : null }));
      apiU4.validate(p, content, name, ctrl.signal).then(
        (r) => {
          if (!ctrl.signal.aborted) setState({ s: "done", v: r.data });
        },
        (e: unknown) => {
          if (ctrl.signal.aborted) return;
          setState({ s: "error", error: e instanceof ApiError ? e : new ApiError(0, "network", "network") });
        },
      );
    }, VALIDATE_DEBOUNCE_MS);
    return () => {
      clearTimeout(timer);
      ctrl.abort();
    };
  }, [p, name, content]);
  return state;
}

/** The last complete answer of a validation state, if any. */
export function lastValidation(st: ValidationState): Validation | null {
  if (st.s === "done") return st.v;
  if (st.s === "checking") return st.last;
  return null;
}
