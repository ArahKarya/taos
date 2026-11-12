import type { QueryKey } from "@tanstack/react-query";
import type { ReactNode } from "react";
import type { ApiError, Result } from "../api/client";
import type { ActionArgs } from "../api/endpointsU3";
import type { Mode } from "../api/types";
import type { ActionResult } from "../api/typesU3";
import type { ActionKind, RiskDirection } from "../lib/confirm";

export interface Fact {
  label: string;
  value: ReactNode;
  tone?: "danger" | "warn";
}

/** Everything a confirmation dialog states and does. Built by the screen, run by the dialog. */
export interface ActionSpec {
  kind: ActionKind;
  profile: string;
  mode: Mode | null;
  title: string;
  effect: string;
  facts: readonly Fact[];
  /** What the server's rules say for this action right now. */
  rules?: ReactNode;
  confirmLabel: string;
  run: (args: ActionArgs) => Promise<Result<ActionResult>>;
  /** Query keys whose data the action changes (refreshed after the answer). */
  invalidate: readonly QueryKey[];
  /** Extra outcome lines from `result` (e.g. positions panic could not close). */
  describe?: (result: ActionResult) => ReactNode;
  onDone?: (result: ActionResult) => void;
  /** Called after a failed send (refusal, error): e.g. `stale_base` prompts a reload. */
  onFail?: (error: ApiError) => void;
  /** Overrides the policy's risk direction (settings-apply that loosens = "increase"). */
  risk?: RiskDirection;
  /** Mode the live band warns about when it differs from `mode` (promotion target). */
  bandMode?: Mode | null;
  /** U5: the target mode the operator must type (policy `typedMode`). */
  confirmMode?: string;
  /** U4a: a write-only value field (policy `secret`); `hint` names the accepted shape. */
  secret?: { name: string; hint: string };
  /** Rich content after the effect line: diffs, exact text with its sha256, checklists. */
  detail?: ReactNode;
  /** A reason the screen holds the confirm button (shown as the block text), or null. */
  held?: string | null;
}

export interface Outcome {
  ok: boolean;
  profile: string;
  title: string;
  text: string;
  /** Audit row id (`web_action:<action_id>`), when the server recorded one. */
  auditId: string | null;
  at: number;
}

export const auditIdOf = (actionId: unknown): string | null => (typeof actionId === "string" && actionId ? `web_action:${actionId}` : null);
