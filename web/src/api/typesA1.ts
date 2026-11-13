/**
 * A1 autopilot (docs/specs/A1-autopilot.md §5, §5.1): `GET /profiles/{p}/autopilot`. The LLM
 * picks actions from a small catalogue; code validates; this read shows what it did. 404/503 =
 * the daemon/dashboard does not have the autopilot yet. Fixtures: tests/fixtures/ui_api/a1.
 */
import type { Iso } from "./types";

export type AutopilotState = "off" | "on" | "halted";
/** Catalogue actions the model may propose (validated by code). */
export type AutopilotCatalogAction = "activate" | "pause" | "tune" | "backtest" | "hold";
/**
 * Rows the autopilot writes itself: a skipped cycle, a halt, the operator's off, refused model
 * output, the controlled daemon restart that makes activations take effect, and the operator's
 * request for a cycle now (`run_now`).
 */
export type AutopilotSystemAction = "skip" | "halt" | "off" | "invalid_output" | "restart" | "run_now";
export type AutopilotAction = AutopilotCatalogAction | AutopilotSystemAction;
export type AutopilotVerdict = "applied" | "rejected" | "skipped" | "failed";

export interface AutopilotQuota {
  actions_used: number;
  actions_max: number;
  backtests_used: number;
  backtests_max: number;
}

export interface AutopilotDecision {
  id: number;
  cycle_id: string;
  at: Iso;
  /** A catalogue or system action; anything else is shown verbatim. */
  action: AutopilotAction | string;
  strategy: string | null;
  /** tune: `{"<path>": number | decimal string}`; backtest: `{mode, days, grid?}`; else `{}`/null. */
  params: Record<string, unknown> | null;
  /** The model's reason (redacted); null on system rows. */
  reason: string | null;
  verdict: AutopilotVerdict | string;
  /** `code: explanation` from the validator or the executor. */
  detail: string | null;
}

export interface Autopilot {
  state: AutopilotState | string;
  reason: string | null;
  /** null = the autopilot never ran on this profile. */
  since: Iso | null;
  next_cycle_at: Iso | null;
  quota: AutopilotQuota;
  /** Whether `autopilot-run-now` would be accepted now; absent on an older daemon (= blocked). */
  run_now?: AutopilotRunNow;
  /** Development mode (never on a real-money profile): no daily quota, cooldown or run-now gap. */
  dev_mode?: boolean;
  /** Newest first, at most 50. */
  decisions: AutopilotDecision[];
}

/** `result` of `autopilot-off` (`result_code` `turned_off` | `already_off`). */
export interface AutopilotOffResult {
  state: "off";
  previous: AutopilotState | string;
  since: Iso | null;
  reason: string | null;
}

/**
 * `run_now` of the read: the same check the daemon makes before moving the cycle. `code`:
 * `autopilot_not_on` | `not_scheduled` | `cycle_running` | `too_soon` (then `available_at`).
 */
export interface AutopilotRunNow {
  allowed: boolean;
  code: string | null;
  available_at: Iso | null;
}

/** `result` of `autopilot-run-now` (`result_code` `requested`): the slot the scheduler now runs. */
export interface AutopilotRunNowResult {
  next_cycle_at: Iso | null;
}
