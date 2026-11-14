/**
 * Types for the U1 read API (`docs/specs/U1-ui-api.md`). Decimal values are strings (`Dec`),
 * timestamps are ISO-8601 UTC strings (`Iso`). Nothing here is parsed to a float.
 */
export type Dec = string;
export type Iso = string;
export type Mode = "paper" | "shadow" | "live_micro" | "live";

export interface Meta {
  api_version: string;
  server_time: Iso;
  limit?: number;
  next_cursor?: string | null;
  load_errors?: number;
}

export interface ApiOk<T> {
  ok: true;
  data: T;
  meta: Meta;
}
export interface ApiErrorBody {
  ok: false;
  /** U3 errors decided by the daemon add `action_id` (and `result_code` for `refused`). */
  error: { code: string; message?: string; [extra: string]: unknown };
}

export type AuthMode = "tailnet" | "token";

export interface TlsStatus {
  not_after: Iso | null;
  days_left: number | null;
  last_reload_error: string | null;
  last_reload_at: Iso | null;
}

export interface Session {
  /** tailnet: no login at all; token: cookie session from POST /login. */
  auth: AuthMode;
  login_required: boolean;
  /** The client address as the server sees it (socket peer). */
  peer: string;
  profiles: string[];
  server_version: string;
  api_version: string;
  server_time: Iso;
  tls: boolean;
  /** null without TLS. */
  tls_status: TlsStatus | null;
  stream: { interval_s: number; heartbeat_s: number; max_duration_s: number };
  poll_interval_s: number;
}

export interface ProfileSummary {
  name: string;
  mode: Mode | null;
  base_currency: string;
  venues: string[];
  available: boolean;
  error: string | null;
}

export interface Venue {
  name: string;
  type: string;
  market: string;
  exchange: string | null;
  testnet: boolean;
}

export interface Equity {
  value: Dec | null;
  at: Iso | null;
  age_s: number | null;
  realized: Dec | null;
  unrealized: Dec | null;
  day_start: Dec | null;
  peak: Dec | null;
  pnl_today: Dec | null;
  drawdown_pct: Dec | null;
}

export interface UsageLimit {
  used_pct: Dec | null;
  limit_pct: Dec | null;
}

export type KillLevel = "kill" | "panic";

export interface KillSwitch {
  active: boolean;
  global: KillLevel | null;
  venues: Record<string, KillLevel>;
}

export type ReconStatus = "ok" | "dust_only" | "mismatch" | "error";

export interface Reconciliation {
  venue: string;
  status: ReconStatus;
  at: Iso | null;
  age_s: number | null;
  diffs: number;
}

export interface Quote {
  symbol: string;
  bid: Dec | null;
  ask: Dec | null;
  last: Dec | null;
  at: Iso | null;
  age_s: number | null;
}

export interface MarketData {
  available: boolean;
  reason: string | null;
  venue: string | null;
  transport: { agent: string; guardian: string } | null;
  quotes: Quote[];
}

export type Severity = "info" | "warning" | "critical";

export interface Alert {
  code: string;
  severity: Severity;
  /** English fallback sentence without numbers; the UI renders from `code` + fields. */
  message: string;
  venue: string | null;
  symbol: string | null;
  age_s: number | null;
  count: number | null;
  value: Dec | null;
  limit: Dec | null;
  mode: string | null;
}

export interface Overview {
  profile: string;
  mode: Mode;
  base_currency: string;
  venues: Venue[];
  equity: Equity;
  realized_pnl_total: Dec | null;
  unrealized_pnl_total: Dec | null;
  daily_loss: UsageLimit;
  drawdown: UsageLimit;
  kill_switch: KillSwitch;
  daemon: { running: boolean; pid: number | null };
  reconciliation: Reconciliation[];
  market_data: MarketData;
  llm: {
    spent_today_usd: Dec | null;
    budget_today_usd: Dec | null;
    unpriced_calls_today: number;
    /** Usage today, also when the model is free (price 0); absent on an older daemon. */
    calls_today?: number;
    input_tokens_today?: number;
    output_tokens_today?: number;
  };
  counts: { open_positions: number; open_orders: number; strategies: number };
  alerts: Alert[];
}

export interface EquityPoint {
  at: Iso;
  equity: Dec;
  realized: Dec | null;
  unrealized: Dec | null;
}
export type Range = "1d" | "7d" | "30d" | "all";
export interface EquitySeries {
  range: Range;
  points: EquityPoint[];
  source_points: number;
  downsampled: boolean;
}

export interface Position {
  id: string;
  venue: string;
  symbol: string;
  side: "long" | "short";
  qty: Dec;
  avg_entry: Dec | null;
  stop_price: Dec | null;
  stop_mode: "native" | "guardian" | null;
  protected: boolean;
  leverage: Dec | null;
  liquidation_price: Dec | null;
  margin: Dec | null;
  realized_pnl: Dec | null;
  unrealized_pnl: Dec | null;
  strategy: string | null;
  opened_at: Iso | null;
  updated_at: Iso | null;
  /** Daemon quote `last` for this symbol on the same venue, only when fresh (R4); else null. */
  mark_price: Dec | null;
  mark_age_s: number | null;
}

export interface KillEvent {
  id: string;
  scope: "global" | "venue";
  venue: string | null;
  mode: KillLevel;
  action: "on" | "off";
  trigger: string;
  actor: string;
  at: Iso;
}

export interface Order {
  id: string;
  client_order_id: string | null;
  venue_order_id: string | null;
  venue: string;
  symbol: string;
  role: string;
  side: "buy" | "sell";
  type: string;
  status: string;
  qty: Dec;
  filled_qty: Dec | null;
  avg_price: Dec | null;
  limit_price: Dec | null;
  trigger_price: Dec | null;
  reduce_only: boolean;
  origin: string;
  strategy: string | null;
  parent_order_id: string | null;
  created_at: Iso | null;
  updated_at: Iso | null;
}

export interface Trade {
  id: string;
  venue: string;
  symbol: string;
  strategy: string | null;
  side: "long" | "short";
  qty: Dec | null;
  entry_price: Dec | null;
  exit_price: Dec | null;
  opened_at: Iso | null;
  closed_at: Iso | null;
  realized_pnl: Dec | null;
  fees: { asset: string; amount: Dec }[];
}
export type TradeState = "closed" | "open" | "all";

export interface Fill {
  id: string;
  order_id: string;
  venue: string;
  symbol: string;
  side: "buy" | "sell";
  role: string;
  qty: Dec;
  price: Dec;
  fee: Dec | null;
  fee_asset: string | null;
  at: Iso;
  strategy: string | null;
}

export type CheckStatus = "passed" | "failed" | "skipped" | "unknown";

export interface RiskCheck {
  check: string;
  status: CheckStatus;
  category: string | null;
  value: string;
  limit: string;
  detail: string;
}

export interface Intent {
  venue: string;
  symbol: string;
  side: "buy" | "sell";
  type: string;
  qty: Dec;
  limit_price: Dec | null;
  trigger_price: Dec | null;
  stop_loss: Dec | null;
  reduce_only: boolean;
  leverage: Dec | null;
  origin: string;
  rationale: string | null;
  created_at: Iso | null;
}

export type Outcome = "approved" | "rejected";

export interface Decision {
  id: string;
  intent_id: string;
  decided_at: Iso;
  outcome: Outcome;
  failed_check: string | null;
  failure_category: "policy" | "transient" | null;
  intent: Intent;
  strategy: string | null;
  order_id: string | null;
  checks: RiskCheck[];
  config_hash: string | null;
}

export interface Strategy {
  name: string;
  version: string;
  status: string;
  decision_mode: string;
  timeframe: string;
  schedule: string | null;
  symbols: string[];
  venues: string[];
  sides: string;
  leverage: Dec | null;
  last_signal: { at: Iso; symbol: string; direction: string; decision: string | null } | null;
}

export interface Signal {
  id: string;
  at: Iso;
  strategy: string;
  venue: string;
  symbol: string;
  direction: "long" | "short" | "flat";
  strength: Dec | null;
  source: string;
  rationale: string | null;
  decision: Outcome | null;
  failed_check: string | null;
  reason: string | null;
}

export interface Job {
  name: string;
  schedule: string;
  next_run_at: Iso | null;
  updated_at: Iso | null;
  last_run: {
    status: "running" | "ok" | "error" | "missed" | "skipped";
    slot: string;
    attempts: number;
    detail: string;
    started_at: Iso | null;
    finished_at: Iso | null;
  } | null;
}

export interface PipelineTask {
  id: string;
  key: string;
  kind: string;
  status: string;
  attempts: number;
  max_attempts: number;
  error: string | null;
}
export interface PipelineRun {
  id: string;
  name: string;
  trigger: string;
  status: string;
  created_at: Iso;
  counts: Record<string, number>;
  tasks: PipelineTask[];
}
export interface Pipeline {
  available: boolean;
  note: string | null;
  runs: PipelineRun[];
  breakers: { kind: string; state: string; until: Iso | null }[];
  proposal: { text: string; run_id: string; at: Iso; label: string } | null;
}

export interface LlmCosts {
  range: Range;
  total_usd: Dec;
  calls: number;
  budget_today_usd: Dec | null;
  spent_today_usd: Dec | null;
  by_day: { day: string; cost_usd: Dec; calls: number }[];
  by_model: { model: string; cost_usd: Dec; calls: number; input_tokens: number; output_tokens: number }[];
  by_task: { task: string; cost_usd: Dec; calls: number }[];
}

export type LimitUnit = "pct" | "quote" | "usd" | "x" | "s" | "count" | "bool";

export interface RiskLimit {
  key: string;
  check: string;
  /** null when the limit is not set in the config. */
  value: string | null;
  unit: LimitUnit | string;
  used: string | null;
  note: string | null;
  note_code: string | null;
}
export interface RiskView {
  limits: RiskLimit[];
  allowlist: Record<string, string[]>;
  config_hash: string | null;
}

export interface Candle {
  open_time: Iso;
  open: Dec;
  high: Dec;
  low: Dec;
  close: Dec;
  volume: Dec;
}
export interface CandleMarker {
  kind: "entry" | "exit" | "stop";
  at: Iso | null;
  price: Dec;
  qty: Dec;
  side: "buy" | "sell";
  order_id: string | null;
}
export interface CandleSeries {
  venue: string;
  symbol: string;
  timeframe: string;
  source: string;
  candles: Candle[];
  markers: CandleMarker[];
}

export const TIMEFRAMES = ["1m", "5m", "15m", "1h", "4h", "1d"] as const;
export type Timeframe = (typeof TIMEFRAMES)[number];

export interface Page<T> {
  items: T[];
  nextCursor: string | null;
  meta: Meta;
}
