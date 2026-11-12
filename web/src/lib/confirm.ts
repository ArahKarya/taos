/**
 * Confirmation rules for write actions (pure, unit-tested). Which actions need the profile name
 * typed and which need a reason is decided here, in one table, not per screen.
 *
 * - risk-reducing (kill, panic, pause): fast to REACH (status bar, `K`), still confirmed; kill and
 *   panic act on the whole profile, so the profile name is typed (the field has focus at once).
 * - risk-increasing (resume, un-pause): typed profile name AND a reason.
 * - neutral (pipeline run, backtest, memory decisions): one explicit confirm click.
 */
export type ActionKind =
  | "kill"
  | "panic"
  | "resume"
  | "strategy_pause"
  | "strategy_resume"
  | "pipeline_run"
  | "backtest_start"
  | "backtest_cancel"
  | "memory_accept"
  | "memory_reject"
  | "fee_waive";

export type RiskDirection = "reduce" | "increase" | "neutral";

export interface ActionPolicy {
  risk: RiskDirection;
  /** The operator must type the profile name. */
  typed: boolean;
  reason: "none" | "optional" | "required";
}

export const ACTION_POLICY: Readonly<Record<ActionKind, ActionPolicy>> = {
  kill: { risk: "reduce", typed: true, reason: "optional" },
  panic: { risk: "reduce", typed: true, reason: "optional" },
  resume: { risk: "increase", typed: true, reason: "required" },
  strategy_pause: { risk: "reduce", typed: false, reason: "optional" },
  strategy_resume: { risk: "increase", typed: true, reason: "required" },
  pipeline_run: { risk: "neutral", typed: false, reason: "none" },
  backtest_start: { risk: "neutral", typed: false, reason: "none" },
  backtest_cancel: { risk: "neutral", typed: false, reason: "none" },
  memory_accept: { risk: "neutral", typed: false, reason: "none" },
  memory_reject: { risk: "neutral", typed: false, reason: "optional" },
  fee_waive: { risk: "neutral", typed: true, reason: "required" },
};

export const REASON_MIN = 3;
export const REASON_MAX = 500;

/** Exact profile name; surrounding spaces are forgiven (phones add them), case is not. */
export function confirmMatches(typed: string, profile: string): boolean {
  return profile.length > 0 && typed.trim() === profile;
}

export function reasonOk(reason: string, rule: ActionPolicy["reason"]): boolean {
  const n = reason.trim().length;
  if (n > REASON_MAX) return false;
  if (rule === "required") return n >= REASON_MIN;
  return true;
}

export interface SubmitState {
  kind: ActionKind;
  profile: string;
  typed: string;
  reason: string;
  pending: boolean;
  canAct: boolean;
  /** The action already finished successfully in this dialog: never send a second one. */
  done: boolean;
}

export type BlockReason = "cannot_act" | "pending" | "done" | "confirm" | "reason" | null;

/** Why the confirm button is disabled (first reason wins), or null when it may be pressed. */
export function submitBlock(st: SubmitState): BlockReason {
  const policy = ACTION_POLICY[st.kind];
  if (!st.canAct) return "cannot_act";
  if (st.done) return "done";
  if (st.pending) return "pending";
  if (policy.typed && !confirmMatches(st.typed, st.profile)) return "confirm";
  if (!reasonOk(st.reason, policy.reason)) return "reason";
  return null;
}

/** The request body fields this action carries besides its own parameters. */
export function confirmFields(kind: ActionKind, profile: string, reason: string): { confirm?: string; reason?: string } {
  const policy = ACTION_POLICY[kind];
  const out: { confirm?: string; reason?: string } = {};
  if (policy.typed) out.confirm = profile;
  const r = reason.trim();
  if (policy.reason !== "none" && r) out.reason = r;
  return out;
}
