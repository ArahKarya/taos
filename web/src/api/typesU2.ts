/**
 * Types for the U2 read API (`docs/specs/U2-ui-api.md`). Same conventions as types.ts: decimals
 * are strings (`Dec`), timestamps ISO-8601 UTC strings (`Iso`).
 */
import type { Dec, Iso, Meta } from "./types";

export type LogLevelName = "DEBUG" | "INFO" | "WARNING" | "ERROR" | "CRITICAL";
export type LogMinLevel = "debug" | "info" | "warning" | "error" | "critical";

/** §1: one record of `taos.log`. */
export interface LogLine {
  id: string;
  ts: Iso | null;
  level: LogLevelName | string | null;
  logger: string | null;
  session: string | null;
  message: string;
  detail: string | null;
  truncated: boolean;
}

export interface LogMeta extends Meta {
  available?: boolean;
  source?: string;
  file?: string;
  scanned_bytes?: number;
  scan_limited?: boolean;
  cursor_expired?: boolean;
}

export interface LogFilter {
  level?: LogMinLevel;
  source?: string;
  q?: string;
}

/** `log` event of `/stream?logs=<p>`: lines oldest first. */
export interface LogEvent {
  profile: string;
  lines: LogLine[];
  dropped: boolean;
  rotated: boolean;
}

/** U4/U5 rows carry lists too (`paths`, `failed`). */
export type AuditValue = string | number | boolean | null | string[];

export interface AuditRef {
  type: string;
  id: string;
}

/** §2. */
export interface AuditEvent {
  id: string;
  at: Iso;
  kind: string;
  summary_code: string;
  actor: string;
  profile: string;
  venue: string | null;
  symbol: string | null;
  ref: AuditRef | null;
  fields: Record<string, AuditValue>;
}

export interface AuditMeta extends Meta {
  kinds?: string[];
  state_available?: boolean;
}

export type ParamValue = AuditValue | AuditValue[] | { [k: string]: AuditValue }[] | Record<string, AuditValue>;

export interface StrategyRule {
  type: string;
  params: Record<string, ParamValue>;
}

export interface StrategySignalRule extends StrategyRule {
  role: "trigger" | "filter" | string;
}

export interface Curation {
  evaluated_at: Iso;
  verdict: "good" | "bad" | "insufficient" | string;
  status_before: string | null;
  status_after: string | null;
  detail: string | null;
}

/** §3. */
export interface StrategyDetail {
  name: string;
  version: string;
  description: string | null;
  status: string;
  pinned: boolean;
  created_by: string | null;
  decision_mode: string;
  timeframe: string;
  schedule: string | null;
  symbols: string[];
  venues: string[];
  sides: string;
  leverage: Dec | null;
  signals: StrategySignalRule[];
  stop: StrategyRule | null;
  sizing: StrategyRule | null;
  risk_overrides: Record<string, Dec>;
  playbook: { markdown: string; bytes: number; truncated: boolean };
  review: { reviewed_at: Iso; matches_file: boolean } | null;
  curation: Curation[];
  last_signal: { at: Iso; symbol: string; direction: string; decision: string | null } | null;
  /** U3: persisted web/daemon backtest jobs (`note_code: "state_unavailable"` when state.db is unreadable). */
  backtests: { persisted: boolean; note_code: string | null; recent?: import("./typesU3").BacktestJob[] };
}

export interface StrategyLoadError {
  folder: string;
  file: string;
  error: string;
}

export interface EventSourceRef {
  id: string;
  channel: string;
  url: string | null;
  title: string | null;
}

/** §4 `events`. */
export interface EventSignal {
  id: string;
  strategy: string;
  symbol: string;
  bias: "bullish" | "bearish" | "neutral" | string;
  confidence: Dec;
  classified_at: Iso;
  expires_at: Iso;
  active: boolean;
  model: string;
  cost_usd: Dec;
  sources: EventSourceRef[];
}

export interface ResearchChannel {
  name: string;
  tier: string;
  actions: string[];
  domains: string[];
  requires_secrets: string[];
  optional_secrets: string[];
  secrets_checked: boolean;
  status: "cooldown" | "paused" | "no_recorded_problem" | string;
  cooldown: { code: string; until: Iso | null } | null;
  pauses: { action: string; backend: string; code: string; until: Iso | null }[];
}

export interface EventFeed {
  strategy: string;
  symbol: string;
  last_attempt_at: Iso | null;
  last_outcome: string | null;
  last_event_at: Iso | null;
  last_bias: string | null;
}

export interface Research {
  channels: ResearchChannel[];
  budget: { max_calls: number; window_minutes: number; web_search: boolean };
  state_available: boolean;
  event_feeds: EventFeed[];
}

export interface RunTask {
  id: string;
  key: string;
  kind: string;
  status: string;
  attempts: number;
  max_attempts: number;
  depends_on: string[];
  tolerate_failed: boolean;
  created_at: Iso;
  updated_at: Iso | null;
  finished_at: Iso | null;
  elapsed_s: number | null;
  error: string | null;
  proposal: { text: string; label: string } | null;
}

/** §4 `pipeline/runs/{id}`. */
export interface PipelineRunDetail {
  id: string;
  name: string;
  trigger: string;
  trigger_kind: string;
  status: string;
  created_at: Iso;
  finished_at: Iso | null;
  elapsed_s: number | null;
  counts: Record<string, number>;
  cost: { per_task: boolean; note_code: string; llm_task: string };
  tasks: RunTask[];
}

/** §5. */
export interface AgentSession {
  id: string;
  origin: string;
  parent_id: string | null;
  model: string | null;
  status: string;
  strategy: string | null;
  started_at: Iso;
  ended_at: Iso | null;
  input_tokens: number;
  output_tokens: number;
  cost_usd: Dec | null;
  messages: number;
  tool_calls: Record<string, number>;
}

export interface MemoryBlock {
  entries: string[];
  updated_at: Iso | null;
  truncated: boolean;
}

export interface AgentMemory {
  agent_notes: MemoryBlock;
  operator_profile: MemoryBlock;
  proposals: { pending: number };
  last_review: { at: Iso; trades: number; status: string; detail: string | null } | null;
}
