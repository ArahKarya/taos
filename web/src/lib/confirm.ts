/**
 * Confirmation rules for write actions (pure, unit-tested). Mirrors the server schema
 * (`taos.webactions.schema.SPECS`, `GET actions`): which actions need the profile name typed and
 * which need a reason. When the server's own list is loaded, the stricter of the two applies.
 *
 * - risk-reducing (kill, panic, strategy pause): fast to REACH (status bar, `Shift+K`), still
 *   confirmed; kill and panic act on the whole profile/venue, so the profile name is typed (the
 *   field has focus at once, Enter sends).
 * - risk-increasing (resume, un-pause): typed profile name; resume also a reason.
 * - neutral (pipeline run, backtest, memory decisions, new chat): one explicit confirm click.
 */
import type { ActionMeta, ActionName } from "../api/typesU3";

export type ActionKind = Exclude<ActionName, "chat">;
export type RiskDirection = "reduce" | "increase" | "neutral";

export interface ActionPolicy {
  risk: RiskDirection;
  /** The operator must type the profile name. */
  typed: boolean;
  reason: boolean;
  /** U5: the target mode must be typed as well (second, separate field). */
  typedMode?: boolean;
  /** U4a: a write-only secret value field. */
  secret?: boolean;
}

export const ACTION_POLICY: Readonly<Record<ActionKind, ActionPolicy>> = {
  kill: { risk: "reduce", typed: true, reason: false },
  panic: { risk: "reduce", typed: true, reason: false },
  resume: { risk: "increase", typed: true, reason: true },
  "strategy-pause": { risk: "reduce", typed: false, reason: false },
  "strategy-unpause": { risk: "increase", typed: true, reason: false },
  "pipeline-run": { risk: "neutral", typed: false, reason: false },
  backtest: { risk: "neutral", typed: false, reason: false },
  "backtest-cancel": { risk: "neutral", typed: false, reason: false },
  "memory-accept": { risk: "neutral", typed: false, reason: false },
  "memory-reject": { risk: "neutral", typed: false, reason: false },
  "chat-new": { risk: "neutral", typed: false, reason: false },
  // U4a: applying settings may loosen limits (the spec raises risk to "increase" then);
  // cancelling a staged loosening only tightens; keys and restarts are always typed.
  "settings-apply": { risk: "neutral", typed: true, reason: false },
  "settings-cancel": { risk: "reduce", typed: false, reason: false },
  "secret-set": { risk: "neutral", typed: true, reason: false, secret: true },
  "secret-unset": { risk: "neutral", typed: true, reason: false },
  "daemon-restart": { risk: "increase", typed: true, reason: false },
  // U4b: saving writes nothing that runs (draft file or staged version); activation does.
  "strategy-save": { risk: "neutral", typed: false, reason: false },
  "strategy-create": { risk: "neutral", typed: false, reason: false },
  "strategy-activate": { risk: "increase", typed: true, reason: false },
  "strategy-archive": { risk: "reduce", typed: true, reason: false },
  "strategy-restore": { risk: "neutral", typed: true, reason: false },
  // U5: promotion = profile name AND target mode typed; demotion reduces risk.
  promote: { risk: "increase", typed: true, reason: false, typedMode: true },
  "promote-commit": { risk: "increase", typed: true, reason: false, typedMode: true },
  "promote-cancel": { risk: "reduce", typed: false, reason: false },
  demote: { risk: "reduce", typed: true, reason: false },
  // A1: switching the autopilot off only takes power away from the LLM, but it acts on every
  // strategy the autopilot manages, so the profile name is typed (like kill).
  "autopilot-off": { risk: "reduce", typed: true, reason: false },
  // A1: a cycle now changes nothing itself, but the LLM may act on real money right after, so
  // the profile name is typed too.
  "autopilot-run-now": { risk: "neutral", typed: true, reason: false },
};

/** Same comparison as the profile name: exact, surrounding spaces forgiven. */
export function modeMatches(typed: string, mode: string): boolean {
  return mode.length > 0 && typed.trim() === mode;
}

/** U4a secret value: 1..512 chars, none of the characters the server refuses (§3.4). */
export function secretShapeOk(value: string): boolean {
  if (value.length === 0 || value.length > 512 || /[\s"'\\#$`]/.test(value)) return false;
  return ![...value].some((c) => c.charCodeAt(0) < 32 || c.charCodeAt(0) === 127);
}

export const REASON_MAX = 500;

/** Local policy merged with the server's declaration: whichever asks for more wins. */
export function policyFor(kind: ActionKind, server: readonly ActionMeta[] | undefined, risk?: RiskDirection): ActionPolicy {
  const base = ACTION_POLICY[kind];
  const local = risk ? { ...base, risk } : base;
  const meta = server?.find((m) => m.name === kind);
  if (!meta) return local;
  return { ...local, typed: local.typed || meta.confirm, reason: local.reason || meta.reason_required };
}

/** Exact profile name; surrounding spaces are forgiven (phones add them), case is not. */
export function confirmMatches(typed: string, profile: string): boolean {
  return profile.length > 0 && typed.trim() === profile;
}

/** Server rule: 1..500 characters after trimming, no control characters except \n and \t. */
export function reasonOk(reason: string): boolean {
  const r = reason.trim();
  if (r.length === 0 || reason.length > REASON_MAX) return false;
  return ![...reason].some((c) => c.charCodeAt(0) < 32 && c !== "\n" && c !== "\t");
}

export interface SubmitState {
  policy: ActionPolicy;
  profile: string;
  typed: string;
  reason: string;
  pending: boolean;
  canAct: boolean;
  /** The action already finished in this dialog: never send a second one. */
  done: boolean;
  /** U5: target mode and what was typed for it. */
  mode?: string;
  typedMode?: string;
  /** U4a: the secret field's current value (only checked, never kept). */
  secret?: string;
  /** The screen's own reason to hold the action (e.g. the cool-off still running). */
  held?: string | null;
}

export type BlockReason = "cannot_act" | "pending" | "done" | "held" | "confirm" | "mode" | "secret" | "reason" | null;

/** Why the confirm button is disabled (most fundamental first), or null when it may be pressed. */
export function submitBlock(st: SubmitState): BlockReason {
  if (!st.canAct) return "cannot_act";
  if (st.done) return "done";
  if (st.pending) return "pending";
  if (st.held) return "held";
  if (st.policy.secret && !secretShapeOk(st.secret ?? "")) return "secret";
  if (st.policy.typed && !confirmMatches(st.typed, st.profile)) return "confirm";
  if (st.policy.typedMode && !modeMatches(st.typedMode ?? "", st.mode ?? "")) return "mode";
  if (st.policy.reason && !reasonOk(st.reason)) return "reason";
  return null;
}

/** Body fields besides the action's own parameters: only what the policy asks for. */
export function confirmFields(policy: ActionPolicy, profile: string, reason: string, mode?: string): { confirm?: string; reason?: string; confirmMode?: string } {
  const out: { confirm?: string; reason?: string; confirmMode?: string } = {};
  if (policy.typed) out.confirm = profile;
  if (policy.reason) out.reason = reason.trim();
  if (policy.typedMode && mode) out.confirmMode = mode;
  return out;
}
