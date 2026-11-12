import type { Alert, Equity, KillSwitch, MarketData, Reconciliation, Session, Severity } from "../api/types";
import { fmt, s as strings } from "../i18n";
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

/** The contract asks for a warning below 14 days or when the last certificate reload failed. */
export const TLS_WARN_DAYS = 14;

/** Client-side alerts about the dashboard server itself (not tied to a profile). */
export function serverAlerts(session: Session | undefined): Alert[] {
  const tls = session?.tls_status;
  if (!tls) return [];
  const out: Alert[] = [];
  if (tls.last_reload_error) {
    out.push({ code: "tls_reload_error", severity: "critical", message: fmt(strings.system.tlsBroken, { msg: tls.last_reload_error }), venue: null, symbol: null, age_s: null, count: null, value: null, limit: null, mode: null });
  }
  if (tls.days_left !== null && tls.days_left < TLS_WARN_DAYS) {
    out.push({ code: "tls_expiring", severity: tls.days_left < 3 ? "critical" : "warning", message: fmt(strings.system.tlsExpiring, { days: tls.days_left }), venue: null, symbol: null, age_s: null, count: null, value: null, limit: null, mode: null });
  }
  return out;
}
