/**
 * U5 types: mode promotion (docs/specs/U5-ui-api.md, fixtures tests/fixtures/ui_api/u5).
 * Decimals stay strings.
 */
import type { Iso, Mode } from "./types";
import type { Significance, StrategySignificance } from "./typesQ1";

export type CheckStatus = "pass" | "fail" | "unknown";

export interface CheckItem {
  id: string;
  label: string;
  source: "cli" | "web" | string;
  status: CheckStatus | string;
  value: string | null;
  threshold: string | null;
  detail: string;
}

export interface NextStep {
  mode: Mode | string;
  applies_here: boolean;
  ready: boolean;
  delayed: boolean;
  delay_s: number;
  commit_window_s: number;
  confirm: string[];
  blocked_by: string[];
}

export interface PromotionStage {
  id: string;
  from_mode: string;
  to_mode: string;
  staged_by: string | null;
  created_at: Iso;
  not_before: Iso;
  expires_at: Iso;
  state: "cooling_off" | "ready" | "expired" | string;
  remaining_s: number;
}

export interface EvalMetrics {
  net_return_pct: string | null;
  max_drawdown_pct: string | null;
  sharpe: string | null;
  expectancy: string | null;
  win_rate_pct: string | null;
  trades: number | null;
  llm_cost: string | null;
}

export interface StrategyEval extends EvalMetrics {
  name: string;
  decision_mode: string | null;
  buy_and_hold_pct: string | null;
  script: EvalMetrics | null;
  script_note: string | null;
  warning: string | null;
  /** Q1 (optional, newer servers): the edge-vs-random warning and the live test (journal windows). */
  warnings?: string[];
  significance_warning?: string | null;
  significance?: StrategySignificance | Significance | null;
}

export interface Promotion {
  evaluated: boolean;
  reason: string | null;
  profile: string;
  current_mode: Mode | string | null;
  running_mode: Mode | string | null;
  restart_required: boolean;
  next: NextStep | null;
  demote: string[];
  checklist: CheckItem[];
  comparison: {
    paper_profile: string;
    matched: number;
    agree: number;
    agreement_pct: string | null;
    disagreements: number;
    only_profile: number;
    only_paper: number;
  } | null;
  evaluation: { since: Iso; until: Iso; baselines: boolean; notes: string[]; strategies: StrategyEval[] } | null;
  warnings: string[];
  guidance: string | null;
  stage: PromotionStage | null;
  evaluated_at: Iso | null;
}

export interface PromotionEvent {
  id: string;
  at: Iso;
  event: "staged" | "cancelled" | "applied" | "demoted" | "refused" | "failed" | string;
  from_mode: string | null;
  to_mode: string | null;
  stage_id: string | null;
  actor: string;
  source: "web" | "cli" | string;
  login: string | null;
  action_id: string | null;
  code: string | null;
  detail: string | null;
  failed: string[];
  not_before: Iso | null;
  expires_at: Iso | null;
  backup: string | null;
}
