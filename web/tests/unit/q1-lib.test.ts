import { describe, expect, it } from "vitest";
import type { StrategyEval } from "../../src/api/typesU5";
import { evalSignificance, strategyWarnings } from "../../src/views/promotion/EvalPanes";
import { noteText, promotionWarningText, sigExplain, sigLabel } from "../../src/i18n/q1";
import { compareObserved, fmtProb, MIN_EPISODES, parseSignificance, parseTrial, pauseAdvised, sigKind, showsP } from "../../src/lib/significance";

const base = {
  status: "random_like",
  trades: 34,
  excluded: 0,
  episodes: 22,
  runs: 1000,
  observed_pct: "4.20",
  random_median_pct: "3.10",
  random_p95_pct: "9.80",
  p_value: "0.0123",
  trials: 7,
  p_adjusted: "0.0830",
  seed: "18446744073709551615",
  notes: ["p adjusted for 7 configurations tried for this strategy"],
};

describe("parseSignificance", () => {
  it("accepts the §1.4 shape", () => {
    expect(parseSignificance(base)).toEqual(base);
  });
  it("tolerates absence and junk (older jobs, sweep, bad payload)", () => {
    expect(parseSignificance(undefined)).toBeNull();
    expect(parseSignificance(null)).toBeNull();
    expect(parseSignificance("strong")).toBeNull();
    expect(parseSignificance([base])).toBeNull();
    expect(parseSignificance({ ...base, status: 3 })).toBeNull();
    expect(parseSignificance({ ...base, observed_pct: 4.2 })).toBeNull();
    expect(parseSignificance({ ...base, episodes: "22" })).toBeNull();
  });
  it("keeps the 64-bit seed as a decimal string (review M6: no precision loss)", () => {
    expect(parseSignificance(base)?.seed).toBe("18446744073709551615");
    expect(parseSignificance({ ...base, seed: "12a" })).toBeNull();
    expect(parseSignificance({ ...base, seed: "" })).toBeNull();
    expect(parseSignificance({ ...base, seed: 1.5 })).toBeNull();
  });
  it("shows a legacy numeric seed (older stored jobs) as digits", () => {
    expect(parseSignificance({ ...base, seed: 1129384756 })?.seed).toBe("1129384756");
  });
  it("fills missing optional parts instead of crashing", () => {
    const rest = Object.fromEntries(Object.entries(base).filter(([key]) => key !== "notes" && key !== "excluded"));
    const s = parseSignificance({ ...rest, p_value: null, p_adjusted: undefined });
    expect(s).toMatchObject({ notes: [], excluded: 0, p_value: null, p_adjusted: null });
  });
  it("drops non-string notes", () => {
    expect(parseSignificance({ ...base, notes: ["a", 3, null] })?.notes).toEqual(["a"]);
  });
});

describe("parseTrial", () => {
  it("reads the trial block or null", () => {
    expect(parseTrial({ spec_sha: "ab", grid_key: "", configs: 1, kind: "run" })).toEqual({ spec_sha: "ab", grid_key: "", configs: 1, kind: "run" });
    expect(parseTrial({ configs: "1" })).toBeNull();
    expect(parseTrial(undefined)).toBeNull();
  });
});

describe("status mapping", () => {
  it("chip kind and label per status", () => {
    expect(sigKind("strong")).toBe("ok");
    expect(sigKind("suggestive")).toBe("warn");
    expect(sigKind("random_like")).toBe("fail");
    expect(sigKind("insufficient")).toBe("skip");
    expect(sigKind("new_status")).toBe("info");
    expect(sigLabel("strong")).toBe("KUAT");
    expect(sigLabel("suggestive")).toBe("INDIKATIF");
    expect(sigLabel("random_like")).toBe("MIRIP ACAK");
    expect(sigLabel("insufficient")).toBe("DATA KURANG");
    expect(sigLabel("new_status")).toBe("NEW_STATUS");
  });
  it("one sentence per status", () => {
    expect(sigExplain("random_like")).toBe("Hasil ini bisa didapat dengan masuk pasar secara acak; belum ada bukti edge.");
    for (const st of ["strong", "suggestive", "insufficient"]) expect(sigExplain(st)).toMatch(/\.$/);
    expect(sigExplain("x")).toContain("x");
  });
  it("p is not shown as evidence when data is insufficient", () => {
    expect(showsP({ ...base, status: "insufficient" })).toBe(false);
    expect(showsP(base)).toBe(true);
  });
});

describe("pauseAdvised (§3.4)", () => {
  it("only random_like with at least 20 episodes", () => {
    expect(MIN_EPISODES).toBe(20);
    expect(pauseAdvised({ ...base, episodes: 20 })).toBe(true);
    expect(pauseAdvised({ ...base, episodes: 19 })).toBe(false);
    expect(pauseAdvised({ ...base, status: "suggestive", episodes: 40 })).toBe(false);
    expect(pauseAdvised(null)).toBe(false);
  });
});

describe("formatting", () => {
  it("p keeps its digits, trailing zeros trimmed", () => {
    expect(fmtProb("0.0830")).toBe("0.083");
    expect(fmtProb("1.000")).toBe("1");
    expect(fmtProb("0.00009999")).toBe("0.00009999");
    expect(fmtProb(null)).toBe("-");
    expect(fmtProb("abc")).toBe("-");
  });
  it("observed vs random median with big.js, never float", () => {
    expect(compareObserved({ ...base, observed_pct: "4.20", random_median_pct: "3.10" })).toBe(1);
    expect(compareObserved({ ...base, observed_pct: "0.1", random_median_pct: "0.10" })).toBe(0);
    expect(compareObserved({ ...base, observed_pct: "-2", random_median_pct: "0.5" })).toBe(-1);
    expect(compareObserved({ ...base, observed_pct: "x" })).toBe(0);
  });
});

describe("server notes and warning in Indonesian", () => {
  it("known notes are translated, unknown ones pass through", () => {
    expect(noteText("fewer than 20 independent episodes; the result is not evidence either way")).toBe("kurang dari 20 episode independen; hasil ini belum menjadi bukti ke arah mana pun");
    expect(noteText("p adjusted for 7 configurations tried for this strategy")).toBe("p disesuaikan untuk 7 konfigurasi yang dicoba pada strategi ini");
    expect(noteText("3 trades excluded (not enough candles)")).toBe("3 trade dikecualikan (candle tidak cukup)");
    expect(noteText("many trades repeat the same market move; the effective sample is the episode count")).toContain("episode");
    expect(noteText("something new")).toBe("something new");
  });
  it("the promotion warning is translated; other warnings are kept", () => {
    expect(promotionWarningText("results so far are indistinguishable from random entries (p_adj=0.4210); consider more paper time before promoting")).toBe(
      "Hasil sejauh ini tidak bisa dibedakan dari entry acak (p disesuaikan 0.4210); pertimbangkan waktu paper lebih lama sebelum promosi.",
    );
    expect(promotionWarningText("x does not beat its script version")).toBe("x does not beat its script version");
    // Bentuk daemon: diawali nama strategi, diakhiri titik.
    expect(promotionWarningText("ema-trend: results so far are indistinguishable from random entries (p_adj=0.9277); consider more paper time before promoting.")).toBe(
      "ema-trend: Hasil sejauh ini tidak bisa dibedakan dari entry acak (p disesuaikan 0.9277); pertimbangkan waktu paper lebih lama sebelum promosi.",
    );
  });
});

describe("promotion evaluation (payload as the daemon sends it)", () => {
  const row = {
    name: "ema-trend", decision_mode: "script", buy_and_hold_pct: null, script: null, script_note: null,
    warning: "baseline note", significance_warning: "ema-trend: results so far are indistinguishable from random entries (p_adj=0.9277); consider more paper time before promoting.",
    significance: { all: base, recent: null, trials: 7, computed_at: "2026-11-13T00:00:00Z" },
    net_return_pct: null, max_drawdown_pct: null, sharpe: null, trades: 3, win_rate_pct: null, llm_cost: null,
  } as unknown as StrategyEval;

  it("reads the `all` window of the journal significance", () => {
    expect(evalSignificance(row)?.status).toBe("random_like");
  });
  it("lists significance_warning with the other warnings", () => {
    expect(strategyWarnings(row)).toEqual(["baseline note", row.significance_warning]);
  });
});
