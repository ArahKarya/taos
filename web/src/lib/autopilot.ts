/**
 * A1 autopilot, pure and unit-tested: state chip, verdict tag, quota bar, params as lines, and
 * the settings rules the UI needs (which paths belong to the group, when a patch turns it on).
 */
import type { AutopilotDecision } from "../api/typesA1";
import type { TagKind } from "../ui/Tag";

export const AUTOPILOT_SECTION = "autopilot";
export const AUTOPILOT_ENABLED = "autopilot.enabled";

export interface StateChip {
  /** CSS classes of the `[ ON ]` chip: OFF muted, ON amber (inverse), HALTED red (inverse). */
  cls: string;
  tone: "muted" | "amber" | "danger" | "unknown";
}

export function stateChip(state: string): StateChip {
  if (state === "on") return { cls: "tag tag-warn", tone: "amber" };
  if (state === "halted") return { cls: "tag tag-danger", tone: "danger" };
  if (state === "off") return { cls: "tag tag-off", tone: "muted" };
  // An unknown state is shown loudly rather than as "off": never assume the safe answer.
  return { cls: "tag tag-warn", tone: "unknown" };
}

const VERDICT_TAG: Record<string, TagKind> = { applied: "ok", rejected: "fail", skipped: "skip", failed: "danger" };

/** Own-key lookup: a server code like `constructor` must never resolve to a prototype member. */
export function lookup<T>(table: Readonly<Record<string, T>>, key: unknown): T | undefined {
  return typeof key === "string" && Object.hasOwn(table, key) ? table[key] : undefined;
}

export function verdictTag(verdict: string): TagKind {
  return lookup(VERDICT_TAG, verdict) ?? "info";
}

/** Rows the autopilot writes itself (not proposals of the model): shown muted. */
export const SYSTEM_ACTIONS: ReadonlySet<string> = new Set(["skip", "halt", "off", "invalid_output", "restart", "run_now"]);

export const isSystemRow = (d: Pick<AutopilotDecision, "action">): boolean => SYSTEM_ACTIONS.has(String(d.action));

/** Text of the reason column: the model's reason, or for a system row its `detail`. */
export const reasonText = (d: Pick<AutopilotDecision, "reason" | "detail">): string => d.reason ?? d.detail ?? "";

/** The off button exists only while the autopilot runs (halted/off: nothing to switch off). */
export const canTurnOff = (state: string): boolean => state === "on";

/** Percent of a quota used, clamped to 0..100; a max of 0 counts as full (nothing allowed). */
export function quotaPct(used: number, max: number): number {
  if (!Number.isFinite(used) || !Number.isFinite(max) || max <= 0) return 100;
  return Math.min(100, Math.max(0, Math.round((used / max) * 100)));
}

function valueText(v: unknown): string {
  if (v === null || v === undefined) return "null";
  if (typeof v === "string") return v;
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  return JSON.stringify(v);
}

/**
 * Params as `path = value` lines. `tune` sends dotted paths already (`signals.rsi.period`);
 * nested objects are flattened the same way so a grid or a nested map stays readable.
 */
export function paramLines(params: Record<string, unknown> | null | undefined, prefix = ""): string[] {
  if (!params || typeof params !== "object") return [];
  return Object.entries(params).flatMap(([k, v]) => {
    const path = prefix ? `${prefix}.${k}` : k;
    if (v !== null && typeof v === "object" && !Array.isArray(v)) return paramLines(v as Record<string, unknown>, path);
    return [`${path} = ${valueText(v)}`];
  });
}

/** Whether a decision row has anything to open (params or a validator/execution note). */
export const hasDetail = (d: Pick<AutopilotDecision, "params" | "detail">): boolean => paramLines(d.params).length > 0 || !!d.detail;

export const decisionKey = (d: Pick<AutopilotDecision, "id">): string => String(d.id);

/** A settings change list turns the autopilot on (the BERBAHAYA review block). */
export function enablesAutopilot(changes: readonly { path: string; value: unknown }[], fileValue: unknown): boolean {
  return fileValue !== true && changes.some((c) => c.path === AUTOPILOT_ENABLED && c.value === true);
}
