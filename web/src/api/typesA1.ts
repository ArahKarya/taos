/**
 * A1 autopilot (docs/specs/A1-autopilot.md §5): `GET /profiles/{p}/autopilot`. The LLM picks
 * actions from a small catalogue; code validates; this read shows what it did. 404/503 = the
 * daemon/dashboard does not have the autopilot yet.
 */
import type { Iso } from "./types";

export type AutopilotState = "off" | "on" | "halted";
export type AutopilotAction = "activate" | "pause" | "tune" | "backtest" | "hold";
export type AutopilotVerdict = "applied" | "rejected" | "skipped" | "failed";

export interface AutopilotQuota {
  actions_used: number;
  actions_max: number;
  backtests_used: number;
  backtests_max: number;
}

export interface AutopilotDecision {
  id: string | number;
  cycle_id: string;
  at: Iso;
  action: AutopilotAction | string;
  strategy: string | null;
  params: Record<string, unknown> | null;
  reason: string;
  verdict: AutopilotVerdict | string;
  detail: string | null;
}

export interface Autopilot {
  state: AutopilotState | string;
  reason: string | null;
  since: Iso | null;
  next_cycle_at: Iso | null;
  quota: AutopilotQuota;
  /** Newest first, at most 50. */
  decisions: AutopilotDecision[];
}
