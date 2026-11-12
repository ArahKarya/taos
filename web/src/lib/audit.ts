import type { AuditEvent, AuditRef, AuditValue } from "../api/typesU2";
import { fmt } from "../i18n";
import { u2 } from "../i18n/u2";
import { fmtNum, isDecimal } from "./decimal";

const t = u2.audit;

/** Decimal fields; everything else (ids, hashes) is shown exactly as recorded. */
const NUMERIC_FIELDS = new Set(["qty", "price"]);

export function fieldText(v: AuditValue | undefined, key = ""): string {
  if (v === null || v === undefined || v === "") return "-";
  if (typeof v === "boolean") return v ? "ya" : "tidak";
  if (typeof v === "number") return String(v);
  if (Array.isArray(v)) return v.length > 0 ? v.join(", ") : "-";
  return NUMERIC_FIELDS.has(key) && isDecimal(v) ? fmtNum(v) : v;
}

function where(e: AuditEvent): string {
  const scope = e.fields.scope;
  if (scope === "global") return t.scope.global ?? "global";
  return fmt(t.scope.venue ?? "venue {venue}", { venue: e.venue ?? fieldText(e.fields.venue) });
}

function outcome(e: AuditEvent): string {
  const o = e.fields.outcome;
  if (o === "approved") return t.outcome.approved ?? "approved";
  if (o === "rejected") return fmt(t.outcome.rejected ?? "rejected {check}", { check: fieldText(e.fields.failed_check) });
  return "-";
}

/** Indonesian sentence for an audit row, chosen by `summary_code`; unknown codes get a generic line. */
export function auditText(e: AuditEvent): string {
  const template = t.summary[e.summary_code];
  if (!template) return fmt(t.unknown, { kind: kindLabel(e.kind), code: e.summary_code });
  const fromFields = Object.fromEntries(Object.entries(e.fields).map(([k, v]) => [k, fieldText(v, k)]));
  const vars: Record<string, string> = { venue: e.venue ?? "-", symbol: e.symbol ?? "-", ...fromFields, where: where(e), outcome: outcome(e) };
  return template.replace(/\{(\w+)\}/g, (_m, k: string) => vars[k] ?? "?");
}

export function isKnownAuditCode(code: string): boolean {
  return code in t.summary;
}

export function kindLabel(kind: string): string {
  return t.kinds[kind] ?? kind.replace(/_/g, " ");
}

export function fieldLabel(key: string): string {
  return t.fieldNames[key] ?? key.replace(/_/g, " ");
}

/** How loud a row is: tag kind for the 6-cell tag. */
export function auditTone(e: AuditEvent): "danger" | "warn" | "info" | "ok" | "skip" {
  if (e.summary_code === "loss_limit_trip" || e.summary_code === "panic_on" || e.summary_code === "guardian_failed") return "danger";
  if (e.kind === "kill_switch" && e.summary_code.endsWith("_on")) return "warn";
  if (e.kind === "reconciliation") return "warn";
  if (e.summary_code === "web_action_failed") return "danger";
  if (e.summary_code === "web_action_refused") return "warn";
  if (e.summary_code === "config_rolled_back" || e.summary_code === "config_rollback_skipped" || e.summary_code === "settings_staged_failed" || e.summary_code === "promotion_failed") return "danger";
  if (e.summary_code === "settings_staged_stale") return "warn";
  if (e.summary_code === "promotion_applied" || e.summary_code === "promotion_refused" || e.summary_code === "settings_staged") return "warn";
  if (e.summary_code.endsWith("_off")) return "ok";
  if (e.kind === "operator_order" && e.fields.outcome === "rejected") return "warn";
  return isKnownAuditCode(e.summary_code) ? "info" : "skip";
}

export interface RefTarget {
  href: string;
  label: string;
}

/** The screen a row points at, or null when no screen shows that record. */
export function refTarget(ref: AuditRef | null, profile: string, fields: Record<string, AuditValue> = {}): RefTarget | null {
  if (!ref) return null;
  const p = encodeURIComponent(profile);
  const id = encodeURIComponent(ref.id);
  switch (ref.type) {
    case "kill_switch_event":
      return { href: `/risiko/${p}#kill-history`, label: t.targets.killHistory ?? "kill" };
    case "order_intent":
      return { href: `/trading/${p}#decisions`, label: t.targets.decisions ?? "decisions" };
    case "risk_config":
      return { href: `/risiko/${p}#limits`, label: t.targets.risk ?? "risk" };
    case "reconciliation":
    case "guardian_event":
      return { href: `/sistem/${p}#services`, label: t.targets.system ?? "system" };
    case "strategy":
      return { href: `/strategi/${p}/${id}`, label: fmt(t.targets.strategy ?? "{id}", { id: ref.id }) };
    case "strategy_curation": {
      const name = typeof fields.strategy === "string" ? fields.strategy : null;
      return name ? { href: `/strategi/${p}/${encodeURIComponent(name)}`, label: fmt(t.targets.strategy ?? "{id}", { id: name }) } : null;
    }
    case "memory_proposal":
      return { href: `/agent/${p}#memory`, label: t.targets.memory ?? "memory" };
    case "pipeline_run":
      return { href: `/riset/${p}?run=${id}`, label: fmt(t.targets.run ?? "{id}", { id: ref.id }) };
    case "settings_change":
      return { href: `/pengaturan/${p}`, label: t.targets.settings ?? "settings" };
    case "strategy_version": {
      const name = typeof fields.strategy === "string" ? fields.strategy : null;
      return name ? { href: `/strategi/${p}/${encodeURIComponent(name)}/versi`, label: fmt(t.targets.strategyVersion ?? "{id}", { id: ref.id }) } : null;
    }
    case "promotion_event":
      return { href: `/sistem/${p}/promosi`, label: t.targets.promotion ?? "promotion" };
    case "agent_session":
      return { href: `/agent/${p}?sesi=${id}`, label: fmt(t.targets.session ?? "{id}", { id: ref.id }) };
    default:
      return null;
  }
}

/** WIB calendar day of a timestamp, for the day separators. */
export function wibDay(iso: string): string {
  const d = new Date(new Date(iso).getTime() + 7 * 3600_000);
  return Number.isNaN(d.getTime()) ? "-" : d.toISOString().slice(0, 10);
}
