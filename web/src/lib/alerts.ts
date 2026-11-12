/**
 * Alerts are rendered in Indonesian from `code` + structured fields; numbers are formatted here
 * (the server's English `message` carries none). Unknown codes fall back to `message` verbatim,
 * so an alert is never dropped.
 */
import type { Alert } from "../api/types";
import { fmt, s } from "../i18n";
import { fmtNum, fmtPct, fmtUsdSmall } from "./decimal";
import { fmtAgeSeconds } from "./time";

const t = s.alerts;

function where(a: Alert): string {
  return a.venue ? fmt(t.onVenue, { venue: a.venue }) : t.wholeProfile;
}

function age(a: Alert): string {
  return fmtAgeSeconds(a.age_s);
}

/** `limit` in seconds as a compact age ("10m"); raw text when it is not an integer. */
function limitAge(a: Alert): string {
  const n = a.limit !== null && /^\d+$/.test(a.limit) ? Number(a.limit) : null;
  return n === null ? (a.limit ?? "-") : fmtAgeSeconds(n);
}

type Render = (a: Alert) => string;

const RENDER: Record<string, Render> = {
  kill_switch_active: (a) => fmt(t.kill, { mode: (a.mode ?? "kill").toUpperCase(), where: where(a) }),
  unprotected_position: (a) => fmt(t.unprotected, { symbol: a.symbol ?? "?", venue: a.venue ?? "?" }),
  reconciliation_mismatch: (a) =>
    fmt(a.mode === "error" ? t.reconError : t.reconMismatch, { venue: a.venue ?? "?", count: a.count ?? "?" }),
  reconciliation_stale: (a) => fmt(t.reconStale, { venue: a.venue ?? "?", age: age(a), limit: limitAge(a) }),
  reconciliation_missing: (a) => (a.venue ? fmt(t.reconMissingVenue, { venue: a.venue }) : t.reconMissing),
  unbooked_tx_fee: (a) => fmt(t.unbookedFee, { venue: a.venue ?? "?", count: a.count ?? "?" }),
  daemon_down: () => t.daemonDown,
  stale_pnl: (a) => fmt(t.stalePnl, { age: age(a), limit: limitAge(a) }),
  stale_quote: (a) => fmt(t.staleQuote, { symbol: a.symbol ?? "?", age: age(a), limit: limitAge(a) }),
  llm_budget_exhausted: (a) => fmt(t.llmBudget, { value: fmtUsdSmall(a.value), limit: fmtUsdSmall(a.limit) }),
  daily_loss_near_limit: (a) => fmt(t.dailyLoss, { value: fmtPct(a.value, 2), limit: fmtPct(a.limit, 1) }),
  strategy_load_errors: (a) => fmt(t.strategyErrors, { count: fmtNum(a.count === null ? null : String(a.count)) }),
};

export function alertText(alert: Alert): string {
  const render = RENDER[alert.code];
  return render ? render(alert) : alert.message;
}

export function isKnownAlert(code: string): boolean {
  return code in RENDER;
}
