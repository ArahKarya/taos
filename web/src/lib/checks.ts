import type { CheckStatus, Decision, RiskCheck } from "../api/types";

export const CHECK_GLYPH: Record<CheckStatus, string> = { passed: "✓", failed: "✗", skipped: "·", unknown: "?" };
export const CHECK_CLASS: Record<CheckStatus, string> = { passed: "text-profit", failed: "text-loss font-bold", skipped: "text-muted", unknown: "text-warn" };

export interface CheckSummary {
  passed: number;
  failed: number;
  skipped: number;
  unknown: number;
}

export function summarize(checks: readonly RiskCheck[]): CheckSummary {
  const out: CheckSummary = { passed: 0, failed: 0, skipped: 0, unknown: 0 };
  for (const c of checks) out[c.status] += 1;
  return out;
}

/** The check that decided a rejection: `failed_check`, else the first failed row. */
export function decisiveCheck(d: Decision): RiskCheck | null {
  if (d.outcome !== "rejected") return null;
  return d.checks.find((c) => c.check === d.failed_check) ?? d.checks.find((c) => c.status === "failed") ?? null;
}

/**
 * Checks exactly in engine order, as the API sends them. The real engine interleaves non-R
 * gates (SANITY, COOLDOWN) with R1..R19, so this must not re-sort by number.
 */
export function orderedChecks(checks: readonly RiskCheck[]): readonly RiskCheck[] {
  return checks;
}

/** Free-text filter used by `/` on the decisions list. */
export function decisionMatches(d: Decision, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  const hay = [d.intent.symbol, d.intent.venue, d.strategy ?? "", d.failed_check ?? "", d.outcome, d.intent.side, decisiveCheck(d)?.detail ?? ""].join(" ").toLowerCase();
  return q.split(/\s+/).every((part) => hay.includes(part));
}
