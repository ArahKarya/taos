/**
 * Types for the U3 write actions (`docs/specs/U3-ui-api.md`, fixtures tests/fixtures/ui_api/u3).
 * Decimals stay strings.
 */
import type { Iso, Session } from "./types";

/** Who the server says is acting: Tailscale `whois`, never a bare address. */
export interface Identity {
  login: string;
  display_name: string | null;
  node: string | null;
  node_id: string | null;
  tags: string[];
  source: string;
}

export interface SessionU3 extends Session {
  identity: Identity | null;
  can_act: boolean;
  /** Why `can_act` is false (translate by code), null when true. */
  act_reason: string | null;
}

export type ActionName =
  | "kill"
  | "panic"
  | "resume"
  | "strategy-pause"
  | "strategy-unpause"
  | "pipeline-run"
  | "backtest"
  | "backtest-cancel"
  | "memory-accept"
  | "memory-reject"
  | "chat"
  | "chat-new"
  // U4a settings + keys
  | "settings-apply"
  | "settings-cancel"
  | "secret-set"
  | "secret-unset"
  | "daemon-restart"
  // U4b strategy editor
  | "strategy-save"
  | "strategy-create"
  | "strategy-activate"
  | "strategy-archive"
  | "strategy-restore"
  // U5 promotion
  | "promote"
  | "promote-commit"
  | "promote-cancel"
  | "demote"
  // A1 autopilot
  | "autopilot-off"
  | "autopilot-run-now";

export interface ActionMeta {
  name: string;
  /** Typed confirmation (the profile name) required. */
  confirm: boolean;
  reason_required: boolean;
  rate_limit: { limit: number; window_s: number };
}

/** `GET /profiles/{p}/actions`: what this session may do on this profile right now. */
export interface ActionsInfo {
  available: boolean;
  reason: string | null;
  identity: Identity | null;
  daemon: { ui_socket: boolean; version: string | null };
  actions: ActionMeta[];
  chat: { available: boolean; reason: string | null };
}

export type ActionStatus = "done" | "accepted" | "refused";

/** Every successful action answers with this (inside the usual envelope). */
export interface ActionResult {
  action_id: string;
  status: ActionStatus;
  /** Translate by this (per action). */
  result_code: string;
  /** Answered from an earlier request with the same idempotency key: nothing ran twice. */
  replayed: boolean;
  result: Record<string, unknown>;
}

export type BacktestStatus = "queued" | "running" | "done" | "failed" | "cancelled" | "timeout" | "interrupted";

export interface BacktestJob {
  id: string;
  strategy: string;
  mode: "run" | "walkforward" | string;
  status: BacktestStatus | string;
  params: Record<string, unknown>;
  requested_by: string | null;
  node: string | null;
  created_at: Iso;
  started_at: Iso | null;
  finished_at: Iso | null;
  elapsed_s: number | null;
  /** Headline numbers as strings (keys may be missing), or null. */
  summary: Record<string, string> | null;
  error: string | null;
}

export interface BacktestDetail extends BacktestJob {
  result: Record<string, unknown> | null;
}

export interface MemoryProposal {
  id: number;
  entry: string;
  /** Content check code of the exact stored text (proves the operator saw it). */
  check: string;
  created_at: Iso;
}

export interface ChatTurn {
  id: string;
  status: "pending" | "done" | "failed" | string;
  login: string | null;
  node: string | null;
  prompt: string;
  reply: string | null;
  session_id: string | null;
  created_at: Iso;
  finished_at: Iso | null;
}
