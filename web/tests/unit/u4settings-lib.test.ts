import { describe, expect, it } from "vitest";
import type { Settings, SettingsField } from "../../src/api/typesU4";
import { errorText, outcomeText } from "../../src/i18n/u3";
import { fieldLabel, formatText, parseErrorText, u4 } from "../../src/i18n/u4settings";
import { ACTION_POLICY, confirmFields, modeMatches, policyFor, secretShapeOk, submitBlock } from "../../src/lib/confirm";
import { clockText, deadlineOf, secondsLeft } from "../../src/lib/remaining";
import { isBack, restartPhase, RESTART_SLOW_S, type RestartWatch } from "../../src/lib/restart";
import { buildPatch, classify, groupDiff, parseInput, pruneDraft, sameValue, splitSymbols, valueText } from "../../src/lib/settings";
import { OUTCOMES_U45, REFUSED_U45 } from "../../src/i18n/codesU45";

const field = (over: Partial<SettingsField>): SettingsField => ({
  path: "risk.max_order_pct",
  label: "Max order size",
  kind: "decimal",
  unit: "pct",
  min: "0",
  max: "100",
  choices: null,
  description: "",
  direction: "higher_loosens",
  limit_kind: "risk",
  apply: "restart",
  value: "2",
  default: "2",
  in_file: true,
  ...over,
});

const order = field({});
const stop = field({ path: "risk.min_stop_atr_mult", unit: "x_atr", direction: "lower_loosens", value: "1", max: null });
const req = field({ path: "risk.require_stop_loss", kind: "bool", unit: null, min: null, max: null, direction: "false_loosens", value: true });
const allow = field({ path: "risk.allowlist.binance", kind: "symbols", unit: null, min: null, max: null, direction: "add_loosens", value: ["BTC/USDT", "ETH/USDT"], default: null });
const notify = field({ path: "gateway.telegram.notify_level", kind: "enum", unit: null, min: null, max: null, choices: ["all", "trades"], direction: "neutral", limit_kind: "none", value: "trades" });
const perDay = field({ path: "risk.max_orders_per_day", kind: "int", unit: "per_day", min: "1", max: null, value: 100 });
const summary = field({ path: "gateway.telegram.daily_summary_at", kind: "time", unit: null, min: null, max: null, direction: "neutral", limit_kind: "none", value: "07:00" });
const budget = field({ path: "llm.research_budget_usd", limit_kind: "budget", value: "2", max: null });

const settings = (delay: boolean, fields = [order, stop, req, allow, notify, perDay, summary, budget]): Pick<Settings, "sections" | "delay_applies"> => ({ sections: [{ key: "risk", title: "Risk", fields }], delay_applies: delay });

describe("parseInput per kind", () => {
  it("decimals stay strings, normalised, with range", () => {
    expect(parseInput(order, " 1.50 ")).toEqual({ ok: true, value: "1.5" });
    expect(parseInput(order, "1e3")).toEqual({ ok: false, error: "format" });
    expect(parseInput(order, "101")).toEqual({ ok: false, error: "max" });
    expect(parseInput(order, "-1")).toEqual({ ok: false, error: "min" });
  });
  it("ints become integers; bool, enum, time, symbols", () => {
    expect(parseInput(perDay, "120")).toEqual({ ok: true, value: 120 });
    expect(parseInput(perDay, "1.5")).toEqual({ ok: false, error: "format" });
    expect(parseInput(perDay, "0")).toEqual({ ok: false, error: "min" });
    expect(parseInput(req, false)).toEqual({ ok: true, value: false });
    expect(parseInput(notify, "none")).toEqual({ ok: false, error: "choice" });
    expect(parseInput(summary, "24:00")).toEqual({ ok: false, error: "format" });
    expect(parseInput(summary, "06:30")).toEqual({ ok: true, value: "06:30" });
    expect(parseInput(allow, "btc/usdt, sol/usdt eth/usdc:usdc")).toEqual({ ok: true, value: ["BTC/USDT", "SOL/USDT", "ETH/USDC:USDC"] });
    expect(parseInput(allow, "BTC/USDT BTC/USDT")).toEqual({ ok: false, error: "duplicate" });
    expect(parseInput(allow, "BTCUSDT")).toEqual({ ok: false, error: "format" });
    expect(parseInput(allow, Array.from({ length: 51 }, (_, i) => `C${i}/USDT`))).toEqual({ ok: false, error: "too_many" });
    expect(splitSymbols(" a/b ,, c/d ")).toEqual(["A/B", "C/D"]);
  });
  it("sameValue compares decimals numerically and symbol lists as sets", () => {
    expect(sameValue(order, "2", "2.00")).toBe(true);
    expect(sameValue(allow, ["A/B", "C/D"], ["C/D", "A/B"])).toBe(true);
  });
});

describe("classify against the file value", () => {
  it("higher, lower and false loosen as declared", () => {
    expect(classify(order, "3", false)[0]?.direction).toBe("loosens");
    expect(classify(order, "1", false)[0]?.direction).toBe("tightens");
    expect(classify(stop, "0.5", false)[0]?.direction).toBe("loosens");
    expect(classify(stop, "2", false)[0]?.direction).toBe("tightens");
    expect(classify(req, false, false)[0]?.direction).toBe("loosens");
    expect(classify(notify, "all", false)[0]?.direction).toBe("neutral");
    expect(classify(order, "2.0", false)).toEqual([]);
  });
  it("an allowlist change with both parts is two rows: removal tightens now, addition loosens", () => {
    const rows = classify(allow, ["BTC/USDT", "SOL/USDT"], true);
    expect(rows.map((r) => [r.direction, r.removed, r.added, r.staged])).toEqual([
      ["tightens", ["ETH/USDT"], null, false],
      ["loosens", null, ["SOL/USDT"], true],
    ]);
  });
  it("only loosening of risk/budget limits is staged, and only when the delay applies", () => {
    expect(classify(order, "3", true)[0]?.staged).toBe(true);
    expect(classify(budget, "5", true)[0]?.staged).toBe(true);
    expect(classify(order, "3", false)[0]?.staged).toBe(false);
    expect(classify(order, "1", true)[0]?.staged).toBe(false);
    expect(classify(notify, "all", true)[0]?.staged).toBe(false);
  });
});

describe("review L1/M2: notify level orders, monitoring is delayed too", () => {
  const level = field({ path: "gateway.telegram.notify_level", kind: "enum", unit: null, min: null, max: null, choices: ["all", "trades", "errors", "none"], direction: "order_loosens", limit_kind: "monitoring", value: "trades" });
  it("a later choice loosens, an earlier one tightens; loosening monitoring is staged when the delay applies", () => {
    expect(classify(level, "errors", true)[0]).toMatchObject({ direction: "loosens", staged: true });
    expect(classify(level, "all", true)[0]).toMatchObject({ direction: "tightens", staged: false });
    expect(classify(level, "none", false)[0]).toMatchObject({ direction: "loosens", staged: false });
  });
});

describe("buildPatch and groupDiff", () => {
  it("sends only changed, valid fields, with API types; invalid ones block", () => {
    const p = buildPatch(settings(true), { "risk.max_order_pct": "1.5", "risk.max_orders_per_day": "150", "risk.require_stop_loss": true, "gateway.telegram.notify_level": "all", "risk.min_stop_atr_mult": "x" });
    expect(p.changes).toEqual([
      { path: "risk.max_order_pct", value: "1.5" },
      { path: "gateway.telegram.notify_level", value: "all" },
      { path: "risk.max_orders_per_day", value: 150 },
    ]);
    expect(p.invalid).toEqual({ "risk.min_stop_atr_mult": "format" });
    const g = groupDiff(p.rows);
    expect(g.tightens.map((r) => r.path)).toEqual(["risk.max_order_pct"]);
    expect(g.loosens.map((r) => [r.path, r.staged])).toEqual([["risk.max_orders_per_day", true]]);
    expect(g.neutral.map((r) => r.path)).toEqual(["gateway.telegram.notify_level"]);
  });
  it("pruneDraft keeps edits after a reload unless the file now has the same value", () => {
    const reloaded = settings(true, [{ ...order, value: "1.5" }, perDay]);
    expect(pruneDraft(reloaded, { "risk.max_order_pct": "1.5", "risk.max_orders_per_day": "150", gone: "1" })).toEqual({ "risk.max_orders_per_day": "150" });
    expect(buildPatch(reloaded, { "risk.max_order_pct": "1.5" }).changes).toEqual([]);
  });
  it("valueText", () => {
    expect(valueText(["A/B"])).toBe("A/B");
    expect(valueText([])).toBe("(kosong)");
    expect(valueText(true)).toBe("ya");
    expect(valueText(null)).toBe("-");
  });
});

describe("countdowns from remaining_s (server clock, not client ISO)", () => {
  it("anchors at the answer time and never goes negative", () => {
    const d = deadlineOf(1200, 1_000_000);
    expect(secondsLeft(d, 1_000_000)).toBe(1200);
    expect(secondsLeft(d, 1_000_000 + 1_199_500)).toBe(1);
    expect(secondsLeft(d, 1_000_000 + 1_300_000)).toBe(0);
    expect(clockText(1200)).toBe("20:00");
    expect(clockText(3725)).toBe("1:02:05");
    expect(clockText(-3)).toBe("00:00");
  });
});

describe("restart follow-up", () => {
  const watch: RestartWatch = { since: 0, prevStarted: "2026-11-12T03:00:00Z", expectedHash: "d".repeat(64), prevRecoveryAt: null };
  const s = (daemon: string, started: string | null, recoveryAt: string | null = null) => ({
    running: { daemon, config_hash: "d".repeat(64), started_at: started, restart_required: false },
    recovery: recoveryAt ? { at: recoveryAt, reason: "x", restored_backup: "b", failed_hash: "f" } : null,
  });
  it("down → back on a new start; a new recovery means rollback", () => {
    expect(restartPhase(watch, s("down", null), false, 5000).s).toBe("down");
    expect(restartPhase(watch, s("up", watch.prevStarted), false, 1000).s).toBe("waiting");
    expect(restartPhase(watch, s("up", "2026-11-12T05:00:16Z"), false, 17_000)).toEqual({ s: "back", elapsedS: 17, runningHash: "d".repeat(64), rolledBack: false });
    expect(restartPhase(watch, s("up", "2026-11-12T05:00:31Z", "2026-11-12T05:00:20Z"), false, 31_000)).toMatchObject({ s: "back", rolledBack: true });
    expect(restartPhase(watch, undefined, true, RESTART_SLOW_S * 1000)).toMatchObject({ s: "down", slow: true });
    expect(isBack(watch, s("up", "x"), true)).toBe(false);
  });
});

describe("confirmation policy for U4/U5 actions", () => {
  it("settings-apply typed; cancel not; secret has a value field; promote types profile AND mode", () => {
    expect(ACTION_POLICY["settings-apply"].typed).toBe(true);
    expect(ACTION_POLICY["settings-cancel"]).toMatchObject({ typed: false, risk: "reduce" });
    expect(ACTION_POLICY["secret-set"]).toMatchObject({ typed: true, secret: true });
    expect(ACTION_POLICY["daemon-restart"].typed).toBe(true);
    expect(ACTION_POLICY.promote).toMatchObject({ typed: true, typedMode: true });
    expect(policyFor("settings-apply", undefined, "increase").risk).toBe("increase");
  });
  it("submitBlock asks for the secret, then the name, then the mode", () => {
    const base = { profile: "demo", typed: "", reason: "", pending: false, canAct: true, done: false };
    expect(submitBlock({ ...base, policy: ACTION_POLICY["secret-set"], secret: "" })).toBe("secret");
    expect(submitBlock({ ...base, policy: ACTION_POLICY["secret-set"], secret: "has space" })).toBe("secret");
    expect(submitBlock({ ...base, policy: ACTION_POLICY["secret-set"], secret: "ok-value" })).toBe("confirm");
    expect(submitBlock({ ...base, typed: "demo", policy: ACTION_POLICY.promote, mode: "live_micro", typedMode: "live" })).toBe("mode");
    expect(submitBlock({ ...base, typed: "demo", policy: ACTION_POLICY.promote, mode: "live_micro", typedMode: " live_micro " })).toBeNull();
    expect(submitBlock({ ...base, typed: "demo", policy: ACTION_POLICY.promote, mode: "live_micro", typedMode: "live_micro", held: "cool-off" })).toBe("held");
    expect(confirmFields(ACTION_POLICY.promote, "demo", "", "live_micro")).toEqual({ confirm: "demo", confirmMode: "live_micro" });
    expect(modeMatches("LIVE", "live")).toBe(false);
    expect(secretShapeOk("a$b")).toBe(false);
    expect(secretShapeOk("x".repeat(513))).toBe(false);
  });
});

describe("translations", () => {
  it("every U4a outcome and refusal code has text; unknown codes fall back with the code", () => {
    for (const k of Object.keys(OUTCOMES_U45)) {
      const [action, code] = k.split(":") as [string, string];
      expect(outcomeText(action, code)).toBe(OUTCOMES_U45[k]);
    }
    for (const code of ["stale_base", "config_invalid", "not_staged", "not_supervised", "secrets_invalid", "restart_pending"]) {
      expect(errorText("refused", code)).toBe(REFUSED_U45[code]);
    }
    expect(errorText("bad_secret_format")).toMatch(/Format kunci/);
    expect(errorText("refused", "brand_new_code")).toContain("brand_new_code");
    expect(outcomeText("settings-apply", "brand_new")).toContain("brand_new");
    expect(errorText("local_peer")).toMatch(/loopback/);
    expect(errorText("refused", "file_changed")).toMatch(/berubah/);
    expect(errorText("span_too_large")).toMatch(/365/);
  });
  it("field labels by path with fallback; units, formats, parse errors", () => {
    expect(fieldLabel("risk.max_order_pct", "x")).toBe("Ukuran order maks");
    expect(fieldLabel("new.path", "New path")).toBe("New path");
    expect(formatText("binance_key")).toMatch(/64/);
    expect(formatText("other")).toBe("other");
    expect(parseErrorText("max", order)).toBe("di atas maksimum 100");
    expect(u4.review.comments).toMatch(/HILANG/);
  });
});
