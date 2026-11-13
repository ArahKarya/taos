/**
 * Q1 types: edge vs random entries (docs/specs/Q1-significance.md §1.4, §2, §3.3).
 * Decimals stay strings.
 */
import type { Iso } from "./types";

export type SigStatus = "insufficient" | "strong" | "suggestive" | "random_like";

export interface Significance {
  status: SigStatus | string;
  trades: number;
  excluded: number;
  episodes: number;
  runs: number;
  observed_pct: string;
  random_median_pct: string;
  random_p95_pct: string;
  p_value: string | null;
  trials: number;
  p_adjusted: string | null;
  /** 64-bit integer as decimal digits (review M6): never parse it into a JS number. */
  seed: string;
  notes: string[];
}

/** The `trial` block of a backtest result (what the daemon records in the trial registry). */
export interface BacktestTrial {
  spec_sha: string;
  grid_key: string;
  configs: number;
  kind: "run" | "sweep" | "walkforward" | string;
}

/** `GET /strategies/{name}/significance`: journal trades of paper/shadow/live. */
export interface StrategySignificance {
  all: Significance | null;
  recent: Significance | null;
  trials: number;
  computed_at: Iso;
}
