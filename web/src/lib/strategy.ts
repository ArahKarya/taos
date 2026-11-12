import type { RiskLimit } from "../api/types";
import type { ParamValue } from "../api/typesU2";
import { toBig } from "./decimal";

/** Limits where a larger number is the stricter one (mirrors risk/snapshot.py _HIGHER_IS_STRICTER). */
export const HIGHER_IS_STRICTER: ReadonlySet<string> = new Set(["min_stop_atr_mult", "liquidation_atr_mult"]);

export type OverrideVerdict = "tighter" | "equal" | "looser" | "unknown";

/**
 * A strategy override against the profile limit. The loader rejects loosening overrides, so
 * "looser" should never arrive; it is shown loudly if it does. "unknown" = no comparable profile
 * value (the limit is not in /risk or is not a number).
 */
export function compareOverride(key: string, value: string, profile: string | null | undefined): OverrideVerdict {
  const v = toBig(value);
  const p = toBig(profile ?? null);
  if (!v || !p) return "unknown";
  const c = v.cmp(p);
  if (c === 0) return "equal";
  const stricter = HIGHER_IS_STRICTER.has(key) ? c > 0 : c < 0;
  return stricter ? "tighter" : "looser";
}

export interface OverrideRow {
  key: string;
  value: string;
  profileValue: string | null;
  unit: string | null;
  check: string | null;
  verdict: OverrideVerdict;
}

export function overrideRows(overrides: Record<string, string>, limits: readonly RiskLimit[] | undefined): OverrideRow[] {
  return Object.entries(overrides)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([key, value]) => {
      const limit = limits?.find((l) => l.key === key);
      return { key, value, profileValue: limit?.value ?? null, unit: limit?.unit ?? null, check: limit?.check ?? null, verdict: compareOverride(key, value, limit?.value) };
    });
}

/** `fast=20 slow=50` style text for scalar params; lists and objects are rendered by the caller. */
export function scalarParams(params: Record<string, ParamValue>): { key: string; text: string }[] {
  return Object.entries(params)
    .filter(([, v]) => v === null || typeof v !== "object")
    .map(([key, v]) => ({ key, text: v === null ? "-" : String(v) }));
}

export interface SourceRef {
  channel: string;
  url: string;
}

/** `params.sources` of an event signal: `[{channel, url}]`, tolerant of odd shapes. */
export function eventSources(params: Record<string, ParamValue>): SourceRef[] {
  const raw = params.sources;
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((x) => {
    if (x && typeof x === "object" && !Array.isArray(x)) {
      const o = x as Record<string, unknown>;
      return [{ channel: typeof o.channel === "string" ? o.channel : "?", url: typeof o.url === "string" ? o.url : "" }];
    }
    return typeof x === "string" ? [{ channel: x, url: "" }] : [];
  });
}

/** Host of a URL for compact display (text only, never a link); the raw text if it does not parse. */
export function hostOf(url: string | null | undefined): string {
  if (!url) return "";
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}
