import { fmtAgeSeconds } from "./time";

export interface Countdown {
  /** true while the moment is still ahead. */
  ahead: boolean;
  /** Compact remaining (ahead) or elapsed (past) time: "3j 12m", "42s". */
  text: string;
  seconds: number;
}

/** Time until (or since) an ISO timestamp, from the client clock. Null for an unparseable value. */
export function countdown(iso: string | null | undefined, now: number = Date.now()): Countdown | null {
  if (!iso) return null;
  const at = Date.parse(iso);
  if (Number.isNaN(at)) return null;
  const diff = (at - now) / 1000;
  return { ahead: diff > 0, text: fmtAgeSeconds(Math.abs(diff)), seconds: diff };
}

/** Whole seconds between two ISO timestamps, or null. */
export function spanSeconds(from: string | null | undefined, to: string | null | undefined): number | null {
  if (!from || !to) return null;
  const a = Date.parse(from);
  const b = Date.parse(to);
  return Number.isNaN(a) || Number.isNaN(b) ? null : Math.max(0, Math.round((b - a) / 1000));
}
