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
  /** What the server's rules say right now (e.g. resume blocked until ...). */
  rules?: ReactNode;
  /** A server rule refuses the action now: the button stays disabled with this text. */
  blockedBy?: string | null;
  confirmLabel: string;
  run: (args: ActionArgs) => Promise<Result<ActionResult>>;
  /** Query keys whose data the action changes (refreshed after the answer). */
  invalidate: readonly QueryKey[];
  onDone?: (result: ActionResult) => void;
}

export interface Outcome {
  ok: boolean;
  profile: string;
  title: string;
  text: string;
  code: string;
  audit: { kind: string; id: string } | null;
  at: number;
}
