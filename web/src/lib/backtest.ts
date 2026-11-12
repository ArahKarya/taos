/** Backtest form rules (pure). Mirrors the server schema; the server checks again. */
const DAY_MS = 86_400_000;
const DATE = /^\d{4}-\d{2}-\d{2}$/;
/** Server: `\d{1,4}[hdw]` for train/test/step/holdout. */
export const SPAN = /^\d{1,4}[hdw]$/;

export function isoDay(ms: number): string {
  return new Date(ms).toISOString().slice(0, 10);
}

/** Default window: the last 90 days ending yesterday (UTC). */
export function defaultRange(now = Date.now(), days = 90): { from: string; to: string } {
  const to = Math.floor(now / DAY_MS) * DAY_MS - DAY_MS;
  return { from: isoDay(to - days * DAY_MS), to: isoDay(to) };
}

export type FormProblem = "format" | "order" | "future" | "too_long" | "too_old" | "span" | null;

/** Server limits (U3 security review): span ≤ 365 days, `from` not older than 3 years. */
export const MAX_SPAN_DAYS = 365;
export const MAX_AGE_YEARS = 3;

export interface BacktestForm {
  mode: "run" | "walkforward";
  from: string;
  to: string;
  train: string;
  test: string;
}

export function formProblem(f: BacktestForm, now = Date.now()): FormProblem {
  if (!DATE.test(f.from) || !DATE.test(f.to)) return "format";
  const a = Date.parse(`${f.from}T00:00:00Z`);
  const b = Date.parse(`${f.to}T00:00:00Z`);
  if (!Number.isFinite(a) || !Number.isFinite(b)) return "format";
  if (b <= a) return "order";
  if (b > now) return "future";
  if ((b - a) / DAY_MS > MAX_SPAN_DAYS) return "too_long";
  const oldest = new Date(now);
  oldest.setUTCFullYear(oldest.getUTCFullYear() - MAX_AGE_YEARS);
  if (a < Date.UTC(oldest.getUTCFullYear(), oldest.getUTCMonth(), oldest.getUTCDate())) return "too_old";
  if (f.mode === "walkforward" && (!SPAN.test(f.train) || !SPAN.test(f.test))) return "span";
  return null;
}

/** "3m 12s" style duration for running/finished jobs. */
export function fmtDuration(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds) || seconds < 0) return "-";
  const s = Math.floor(seconds);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${String(s % 60).padStart(2, "0")}s`;
  return `${Math.floor(m / 60)}j ${String(m % 60).padStart(2, "0")}m`;
}
