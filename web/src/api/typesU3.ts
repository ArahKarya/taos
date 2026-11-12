/**
 * Types for the U3 write actions (`docs/specs/U3-ui-api.md`). Decimals stay strings.
 */
import type { Dec, Iso, Session } from "./types";

/** Who the server says is acting (from `tailscale whois`, never a bare address). */
export interface Identity {
  login: string;
  device: string;
}

export interface SessionU3 extends Session {
  identity: Identity | null;
  can_act: boolean;
  /** Why `can_act` is false (translated by code), null when it is true. */
  can_act_code?: string | null;
}

/** Every action answers with this (inside the usual envelope). */
export interface ActionResult {
  action: string;
  /** Translate by this. */
  code: string;
  /** The audit row the action wrote (open it in Audit). */
  audit: { kind: string; id: string } | null;
  /** True when the server answered from an earlier request with the same idempotency key. */
  replayed: boolean;
  /** Action-specific extras (run id, job id, ...). */
  data?: Record<string, unknown> | null;
}

export interface KillBody {
  scope: "global" | "venue";
  venue?: string;
}

export interface ResumeRule {
  /** Resume is possible now. */
  allowed: boolean;
  /** Translate by this when not allowed (e.g. loss_limit_active). */
  code: string | null;
  /** When the rule stops blocking (e.g. next WIB day for a daily loss limit), or null. */
  until: Iso | null;
  /** The trigger of the active kill (R15/R16 = loss limit, operator, ...). */
  trigger: string | null;
}

export interface ActionState {
  /** Resume rules per scope key: "global" or the venue name. */
  resume: Record<string, ResumeRule>;
  open_positions: number;
  open_orders: number;
  /** Strategies an operator paused (U3); absent on servers that do not report it. */
  paused_strategies?: string[];
}

export type BacktestStatus = "queued" | "running" | "done" | "failed" | "cancelled";

export interface BacktestJob {
  id: string;
  strategy: string;
  status: BacktestStatus;
  params: { from: string; to: string; symbols: string[]; timeframe: string | null };
  created_at: Iso;
  started_at: Iso | null;
  finished_at: Iso | null;
  /** 0..1 as a decimal string while running, null when unknown. */
  progress: Dec | null;
  actor: string;
  error_code: string | null;
  result: BacktestResult | null;
}

export interface BacktestResult {
  trades: number;
  win_rate: Dec | null;
  total_return_pct: Dec | null;
  max_drawdown_pct: Dec | null;
  sharpe: Dec | null;
  profit_factor: Dec | null;
  fees: Dec | null;
  final_equity: Dec | null;
  base_currency: string;
}

export interface BacktestLimits {
  max_days: number;
  min_from: string | null;
  timeframes: string[];
  max_running: number;
}

export interface MemoryProposal {
  id: string;
  target: "operator_profile" | "agent_notes";
  entry: string;
  created_at: Iso;
  source_session: string | null;
}

export interface FeeToWaive {
  tx_id: string;
  venue: string;
  fee: Dec;
  fee_asset: string;
  failed_at: Iso;
  error: string | null;
}

export type ChatRole = "operator" | "agent" | "system";

export interface ChatMessage {
  id: string;
  role: ChatRole;
  text: string;
  at: Iso;
  /** Identity of the operator who wrote it (web) or the channel (telegram). */
  author: string | null;
  channel: "web" | "telegram" | "cli" | null;
}

export interface ChatState {
  busy: boolean;
  budget: { spent_today_usd: Dec | null; budget_today_usd: Dec | null; exhausted: boolean };
  daemon_running: boolean;
}

/** Streamed reply events (fetch body, SSE framing). */
export type ChatEvent =
  | { event: "start"; data: { message_id: string; reply_id: string } }
  | { event: "delta"; data: { reply_id: string; text: string } }
  | { event: "done"; data: { reply_id: string; code: string } }
  | { event: "error"; data: { code: string } };
