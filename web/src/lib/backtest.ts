/** Backtest form rules (pure). The server checks again; this only keeps the form honest. */
import type { BacktestLimits } from "../api/typesU3";

const DAY_MS = 86_400_000;
const DATE = /^\d{4}-\d{2}-\d{2}$/;

export function isoDay(ms: number): string {
  return new Date(ms).toISOString().slice(0, 10);
}

/** Default window: the last 90 days (or the server maximum) ending yesterday (UTC). */
export function defaultRange(limits: Pick<BacktestLimits, "max_days"> | null, now = Date.now()): { from: string; to: string } {
  const days = Math.min(90, limits?.max_days ?? 90);
  const to = Math.floor(now / DAY_MS) * DAY_MS - DAY_MS;
  return { from: isoDay(to - days * DAY_MS), to: isoDay(to) };
}

export type RangeProblem = "format" | "order" | "too_long" | "too_early" | "future" | null;

export function rangeProblem(from: string, to: string, limits: BacktestLimits | null, now = Date.now()): RangeProblem {
  if (!DATE.test(from) || !DATE.test(to)) return "format";
  const a = Date.parse(`${from}T00:00:00Z`);
  const b = Date.parse(`${to}T00:00:00Z`);
  if (!Number.isFinite(a) || !Number.isFinite(b)) return "format";
  if (b <= a) return "order";
  if (b > now) return "future";
  if (limits && (b - a) / DAY_MS > limits.max_days) return "too_long";
  if (limits?.min_from && from < limits.min_from) return "too_early";
  return null;
}

/** 0..100 from a decimal-string fraction, or null. Display only (never money). */
export function progressPct(progress: string | null): number | null {
  if (progress === null || !/^\d+(\.\d+)?$/.test(progress)) return null;
  return Math.max(0, Math.min(100, Math.floor(Number(progress) * 100)));
}
