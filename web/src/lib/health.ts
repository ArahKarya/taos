import type { Equity, KillSwitch, MarketData, Reconciliation, Severity } from "../api/types";
import type { TagKind } from "../ui/Tag";
import { toBig } from "./decimal";
import { fmtAgeSeconds } from "./time";

/** PnL today as % of day-start equity, as a decimal string; null without both values. */
export function pnlTodayPct(equity: Equity): string | null {
  const pnl = toBig(equity.pnl_today);
  const start = toBig(equity.day_start);
  if (pnl === null || start === null || start.eq(0)) return null;
  return pnl.div(start).times(100).toFixed(4);
}

export interface Health {
  tag: TagKind;
  text: string;
}

const RECON_RANK: Record<string, number> = { ok: 0, dust_only: 1, mismatch: 2, error: 3 };

export function reconHealth(rows: readonly Reconciliation[]): Health {
  if (rows.length === 0) return { tag: "off", text: "-" };
  const worst = [...rows].sort((a, b) => (RECON_RANK[b.status] ?? 3) - (RECON_RANK[a.status] ?? 3))[0] as Reconciliation;
  const oldest = Math.max(...rows.map((r) => r.age_s ?? 0));
  const tag: TagKind = worst.status === "ok" ? "ok" : worst.status === "dust_only" ? "warn" : "fail";
  const status = worst.status === "ok" ? "" : `${worst.venue} ${worst.status} `;
  return { tag, text: `${status}${fmtAgeSeconds(oldest)}` };
}

/** Quote age above this many seconds reads as stale on screen (the API flags per-profile limits). */
export const QUOTE_STALE_S = 30;

export function feedHealth(md: MarketData): Health {
  if (!md.available) return { tag: "off", text: md.reason ?? "-" };
  const ages = md.quotes.map((q) => q.age_s).filter((a): a is number => a !== null);
  const age = ages.length ? Math.max(...ages) : null;
  const transport = md.transport ? (md.transport.agent === "websocket" ? "ws" : md.transport.agent) : "?";
  const tag: TagKind = age === null ? "warn" : age > QUOTE_STALE_S ? "warn" : transport === "ws" ? "ok" : "info";
  return { tag, text: `${transport} ${age === null ? "-" : fmtAgeSeconds(age)}` };
}

export function killText(kill: KillSwitch): string {
  if (kill.global) return `${kill.global} global`;
  const venues = Object.entries(kill.venues);
  if (venues.length === 0) return "off";
  return venues.map(([v, level]) => `${v}:${level}`).join(" ");
}

export function severityTag(severity: Severity | string): TagKind {
  if (severity === "critical") return "danger";
  if (severity === "warning") return "warn";
  return "info";
}

export function severityRank(severity: Severity | string): number {
  return severity === "critical" ? 0 : severity === "warning" ? 1 : 2;
}

/** The last quote price the daemon holds for a symbol (used as the mark in the positions table). */
export function markFor(md: MarketData | undefined, symbol: string): string | null {
  const q = md?.quotes.find((x) => x.symbol === symbol);
  return q?.last ?? null;
}
