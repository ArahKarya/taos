/** Q1 mock (invented values): edge vs random entries for backtest results and journal trades. */
import type { Significance, StrategySignificance } from "../src/api/typesQ1";

type Sig = Significance;

const NOTE_FEW = "fewer than 20 independent episodes; the result is not evidence either way";
const noteTrials = (n: number) => `p adjusted for ${n} configurations tried for this strategy`;

function sig(status: Sig["status"], over: Partial<Sig> = {}): Sig {
  const base: Sig = {
    status,
    trades: 42,
    excluded: 0,
    episodes: 31,
    runs: 1000,
    observed_pct: "6.41",
    random_median_pct: "1.12",
    random_p95_pct: "4.87",
    p_value: "0.002997",
    trials: 1,
    p_adjusted: "0.002997",
    seed: "7342915520017",
    notes: [],
  };
  return { ...base, ...over };
}

export const SIG_RANDOM = (trials = 7): Sig =>
  sig("random_like", { trades: 18, episodes: 22, observed_pct: "3.42", random_median_pct: "2.95", random_p95_pct: "8.10", p_value: "0.3846", trials, p_adjusted: "0.9653", seed: "1129384756", notes: [noteTrials(trials)] });

/** Backtest result blocks: `run`/`walkforward` get a test, sweep does not (spec §2). */
export function backtestQ1(mode: string, odd: boolean, configs = 1): Record<string, unknown> {
  const trial = { spec_sha: "3f9a5c0e1b7d2a4c", grid_key: "", configs, kind: mode };
  if (mode === "sweep") return { trial };
  return { trial, significance: odd ? SIG_RANDOM(3) : sig("strong", { trials: 3, p_adjusted: "0.008969", notes: [noteTrials(3)] }) };
}

/** One shape per strategy name so every status can be seen in the mock. */
export function liveSignificance(strategy: string, empty: boolean, now: number): StrategySignificance {
  const computed_at = new Date(now).toISOString();
  if (empty) return { all: null, recent: null, trials: 1, computed_at };
  if (strategy === "momentum") {
    return {
      all: sig("suggestive", { trades: 63, episodes: 41, observed_pct: "5.18", random_median_pct: "1.40", random_p95_pct: "5.02", p_value: "0.01099", trials: 3, p_adjusted: "0.03261", notes: [noteTrials(3)] }),
      recent: sig("random_like", { trades: 30, episodes: 24, observed_pct: "-0.62", random_median_pct: "0.31", random_p95_pct: "3.77", p_value: "0.6713", trials: 3, p_adjusted: "0.9630", notes: [noteTrials(3)] }),
      trials: 3,
      computed_at,
    };
  }
  if (strategy === "mean-revert") {
    const few = sig("insufficient", { trades: 11, episodes: 9, observed_pct: "1.05", random_median_pct: "0.22", random_p95_pct: "2.40", p_value: "0.2238", p_adjusted: "0.2238", notes: [NOTE_FEW, "2 trades excluded (not enough candles)"], excluded: 2 });
    return { all: few, recent: few, trials: 1, computed_at };
  }
  return { all: sig("strong", { trials: 2, p_adjusted: "0.005985", notes: [noteTrials(2)] }), recent: sig("suggestive", { trades: 30, episodes: 21, p_value: "0.01598", trials: 2, p_adjusted: "0.03170", notes: [noteTrials(2)] }), trials: 2, computed_at };
}

/** The §3.2 promotion warning, as the evaluator writes it. */
export const randomWarning = (pAdj: string) => `results so far are indistinguishable from random entries (p_adj=${pAdj}); consider more paper time before promoting`;
