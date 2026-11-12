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
};

export const REASON_MAX = 500;

/** Local policy merged with the server's declaration: whichever asks for more wins. */
export function policyFor(kind: ActionKind, server: readonly ActionMeta[] | undefined): ActionPolicy {
  const local = ACTION_POLICY[kind];
  const meta = server?.find((m) => m.name === kind);
  if (!meta) return local;
  return { risk: local.risk, typed: local.typed || meta.confirm, reason: local.reason || meta.reason_required };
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
}

export type BlockReason = "cannot_act" | "pending" | "done" | "confirm" | "reason" | null;

/** Why the confirm button is disabled (most fundamental first), or null when it may be pressed. */
export function submitBlock(st: SubmitState): BlockReason {
  if (!st.canAct) return "cannot_act";
  if (st.done) return "done";
  if (st.pending) return "pending";
  if (st.policy.typed && !confirmMatches(st.typed, st.profile)) return "confirm";
  if (st.policy.reason && !reasonOk(st.reason)) return "reason";
  return null;
}

/** Body fields besides the action's own parameters: only what the policy asks for. */
export function confirmFields(policy: ActionPolicy, profile: string, reason: string): { confirm?: string; reason?: string } {
  const out: { confirm?: string; reason?: string } = {};
  if (policy.typed) out.confirm = profile;
  if (policy.reason) out.reason = reason.trim();
  return out;
}
