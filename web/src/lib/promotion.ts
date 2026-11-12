/**
 * Pure helpers of the promotion screen (U5). The server decides readiness and timing; these only
 * map its answer to what the screen shows. `unknown` never counts as passing.
 */
import type { TagKind } from "../ui/Tag";
import type { CheckItem, PromotionStage } from "../api/typesU5";

export interface CheckTag {
  kind: TagKind;
  label: string;
}

/** `[ OK ]` pass, `[FAIL]` fail, `[ ?? ]` unknown or anything unexpected (fails closed). */
export function checkTag(status: string): CheckTag {
  if (status === "pass") return { kind: "ok", label: " OK " };
  if (status === "fail") return { kind: "fail", label: "FAIL" };
  return { kind: "warn", label: " ?? " };
}

export const passes = (c: CheckItem): boolean => c.status === "pass";

/** Item ids that block: the server's `blocked_by` plus any item not passing (never fewer). */
export function blockers(checklist: readonly CheckItem[], blockedBy: readonly string[]): string[] {
  const failing = checklist.filter((c) => !passes(c)).map((c) => c.id);
  return [...new Set([...blockedBy, ...failing])];
}

export type StagePhase = "cooling_off" | "ready" | "expired";

/**
 * Phase of a stage after `left` seconds of the countdown the server's `remaining_s` started:
 * a cooling-off stage whose countdown ran out is ready (its window then runs for
 * `windowS`); a ready stage whose countdown ran out has expired. The next refresh brings the
 * server's own state; this only keeps the screen honest in between.
 */
export function stagePhase(stage: Pick<PromotionStage, "state">, left: number | null): StagePhase {
  const state = stage.state === "cooling_off" || stage.state === "ready" ? stage.state : "expired";
  if (left === null || left > 0) return state;
  return state === "cooling_off" ? "ready" : "expired";
}

/** Commit is offered only in the window; the daemon re-checks with its own clock anyway. */
export function canCommit(phase: StagePhase): boolean {
  return phase === "ready";
}

/** Profile names the CLI accepts for --paper / --script-profile; "" = not given. */
export const PROFILE_NAME = /^[a-z0-9][a-z0-9_-]{0,63}$/;

export function profileNameOk(name: string): boolean {
  return name === "" || PROFILE_NAME.test(name);
}

/** Modes that move real money: the screen turns loud for them. */
export function isLiveMode(mode: string | null | undefined): boolean {
  return mode === "live" || mode === "live_micro";
}

/** `900` -> `15 menit`, `3600` -> `60 menit`, `45` -> `45 detik`. */
export function durationText(seconds: number): string {
  if (seconds < 60) return `${Math.max(0, Math.round(seconds))} detik`;
  return `${Math.round(seconds / 60)} menit`;
}
