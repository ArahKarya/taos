import type { QueryKey } from "@tanstack/react-query";
import type { ReactNode } from "react";
import type { Result } from "../api/client";
import type { ActionArgs } from "../api/endpointsU3";
import type { Mode } from "../api/types";
import type { ActionResult } from "../api/typesU3";
import type { ActionKind } from "../lib/confirm";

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
