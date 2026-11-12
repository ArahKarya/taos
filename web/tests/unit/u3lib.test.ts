import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { actorFrom } from "../../src/actions/actor";
import { resumeRuleText } from "../../src/actions/killSpecs";
import { cannotActText, errorText, outcomeText, ruleText, u3 } from "../../src/i18n/u3";
import { defaultRange, progressPct, rangeProblem } from "../../src/lib/backtest";
import { ACTION_POLICY, confirmFields, confirmMatches, reasonOk, submitBlock, type ActionKind, type SubmitState } from "../../src/lib/confirm";
import { keepKeyAfter, newIdempotencyKey } from "../../src/lib/idempotency";
import { parseSse } from "../../src/lib/sse";

const base: SubmitState = { kind: "kill", profile: "live", typed: "live", reason: "", pending: false, canAct: true, done: false };

describe("confirmation policy", () => {
  it("risk-reducing actions never need a reason; risk-increasing ones need typed name AND reason", () => {
    for (const [kind, p] of Object.entries(ACTION_POLICY)) {
      if (p.risk === "increase") {
        expect(p.typed, kind).toBe(true);
        expect(p.reason, kind).toBe("required");
      }
      if (p.risk === "reduce") expect(p.reason, kind).not.toBe("required");
    }
  });

  it("kill and panic act on the whole profile, so the name is typed", () => {
    expect(ACTION_POLICY.kill.typed).toBe(true);
    expect(ACTION_POLICY.panic.typed).toBe(true);
  });

  it("matches the profile name exactly, forgiving surrounding spaces only", () => {
    expect(confirmMatches("live", "live")).toBe(true);
    expect(confirmMatches("  live ", "live")).toBe(true);
    expect(confirmMatches("Live", "live")).toBe(false);
    expect(confirmMatches("liv", "live")).toBe(false);
    expect(confirmMatches("live_micro", "live")).toBe(false);
    expect(confirmMatches("", "")).toBe(false);
  });

  it("reason rules", () => {
    expect(reasonOk("", "required")).toBe(false);
    expect(reasonOk("  ab ", "required")).toBe(false);
    expect(reasonOk("abc", "required")).toBe(true);
    expect(reasonOk("", "optional")).toBe(true);
    expect(reasonOk("x".repeat(501), "optional")).toBe(false);
  });

  it("explains why the button is disabled, most fundamental reason first", () => {
    expect(submitBlock(base)).toBeNull();
    expect(submitBlock({ ...base, canAct: false, typed: "" })).toBe("cannot_act");
    expect(submitBlock({ ...base, done: true, pending: true })).toBe("done");
    expect(submitBlock({ ...base, pending: true })).toBe("pending");
    expect(submitBlock({ ...base, typed: "liv" })).toBe("confirm");
    expect(submitBlock({ ...base, kind: "resume", reason: "" })).toBe("reason");
    expect(submitBlock({ ...base, kind: "resume", reason: "loss reviewed" })).toBeNull();
    expect(submitBlock({ ...base, kind: "pipeline_run", typed: "" })).toBeNull();
  });

  it("puts confirm/reason into the body only where the policy asks", () => {
    expect(confirmFields("kill", "demo", "")).toEqual({ confirm: "demo" });
    expect(confirmFields("kill", "demo", " fat finger ")).toEqual({ confirm: "demo", reason: "fat finger" });
    expect(confirmFields("pipeline_run", "demo", "ignored")).toEqual({});
    expect(confirmFields("strategy_pause", "demo", "")).toEqual({});
    expect(confirmFields("resume", "demo", "ok now")).toEqual({ confirm: "demo", reason: "ok now" });
  });
});

describe("idempotency keys", () => {
  it("are unique UUID-like strings", () => {
    const keys = new Set(Array.from({ length: 200 }, () => newIdempotencyKey()));
    expect(keys.size).toBe(200);
    for (const k of keys) expect(k).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);
  });

  it("falls back to getRandomValues without randomUUID (plain-http origin)", () => {
    const original = crypto.randomUUID;
    Object.defineProperty(crypto, "randomUUID", { value: undefined, configurable: true });
    try {
      expect(newIdempotencyKey()).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
    } finally {
      Object.defineProperty(crypto, "randomUUID", { value: original, configurable: true });
    }
  });

  it("is kept only while the outcome is unknown", () => {
    expect(keepKeyAfter(0, "network")).toBe(true);
    expect(keepKeyAfter(504, "rpc_timeout")).toBe(true);
    expect(keepKeyAfter(503, "busy")).toBe(true);
    expect(keepKeyAfter(409, "action_in_progress")).toBe(true);
    expect(keepKeyAfter(400, "confirm_mismatch")).toBe(false);
    expect(keepKeyAfter(409, "loss_limit_active")).toBe(false);
    expect(keepKeyAfter(403, "not_operator")).toBe(false);
  });
});

describe("U3 text by code", () => {
  it("translates every known code and falls back with the code for unknown ones", () => {
    for (const code of Object.keys(u3.outcome)) expect(outcomeText(code)).toBe(u3.outcome[code]);
    for (const code of Object.keys(u3.errors)) expect(errorText(code)).toBe(u3.errors[code]);
    expect(outcomeText("brand_new")).toContain("brand_new");
    expect(errorText("brand_new")).toContain("brand_new");
    expect(cannotActText("brand_new")).toContain("brand_new");
    expect(cannotActText(null)).toContain("cannot_act");
    expect(ruleText("loss_limit_active")).toBe(u3.rules.loss_limit_active);
    expect(ruleText("unheard_of")).toContain("unheard_of");
  });

  it("has a translation for every code the mock server can answer", () => {
    const src = readFileSync(join(__dirname, "../../mock/u3.ts"), "utf8");
    const errors = [...src.matchAll(/no\(\d{3}, "([a-z_]+)"/g)].map((m) => m[1] as string);
    const outcomes = [...src.matchAll(/okOut\([^,]+, "([a-z_]+)"/g)].map((m) => m[1] as string);
    expect(errors.length).toBeGreaterThan(10);
    for (const c of new Set(errors)) expect(u3.errors[c] ?? u3.rules[c], c).toBeTruthy();
    for (const c of new Set(outcomes)) expect(u3.outcome[c], c).toBeTruthy();
  });

  it("every action kind has a confirm policy and every can_act code a sentence", () => {
    const kinds: ActionKind[] = ["kill", "panic", "resume", "strategy_pause", "strategy_resume", "pipeline_run", "backtest_start", "backtest_cancel", "memory_accept", "memory_reject", "fee_waive"];
    for (const k of kinds) expect(ACTION_POLICY[k]).toBeDefined();
    for (const c of Object.keys(u3.cannotAct)) expect(cannotActText(c)).toBe(u3.cannotAct[c]);
  });
});

describe("acting identity", () => {
  it("can act only with an identity and can_act true", () => {
    expect(actorFrom(undefined).loading).toBe(true);
    const ok = actorFrom({ auth: "tailnet", identity: { login: "a@b", device: "pc" }, can_act: true });
    expect(ok).toMatchObject({ canAct: true, reasonCode: null });
    expect(actorFrom({ auth: "tailnet", identity: null, can_act: true })).toMatchObject({ canAct: false, reasonCode: "no_identity" });
    expect(actorFrom({ auth: "token", identity: null, can_act: false })).toMatchObject({ canAct: false, reasonCode: "token_mode" });
    expect(actorFrom({ auth: "tailnet", identity: { login: "a", device: "b" }, can_act: false, can_act_code: "not_operator" })).toMatchObject({ canAct: false, reasonCode: "not_operator" });
    // An older server without U3 keys cannot act.
    expect(actorFrom({ auth: "tailnet" }).canAct).toBe(false);
  });
});

describe("resume rule text", () => {
  it("unknown rule does not block (the server still checks)", () => {
    expect(resumeRuleText(null).blocked).toBeNull();
  });
  it("loss-limit kill blocks with the until time", () => {
    const r = resumeRuleText({ allowed: false, code: "loss_limit_active", until: "2026-11-12T17:00:00Z", trigger: "R15" });
    expect(r.blocked).toContain("2026-11-13 00:00:00");
    expect(r.lines.join(" ")).toContain("R15");
    expect(r.lines.join(" ")).toContain(u3.rules.loss_limit_active);
  });
  it("allowed resume says so", () => {
    const r = resumeRuleText({ allowed: true, code: null, until: null, trigger: "operator" });
    expect(r.blocked).toBeNull();
    expect(r.lines).toContain(u3.resume.allowed);
  });
});

describe("backtest form", () => {
  const limits = { max_days: 365, min_from: "2024-01-01", timeframes: ["1h"], max_running: 1 };
  const now = Date.parse("2026-11-12T10:00:00Z");
  it("default range ends yesterday and fits the limit", () => {
    expect(defaultRange(limits, now)).toEqual({ from: "2026-08-13", to: "2026-11-11" });
    expect(defaultRange({ max_days: 30 }, now).from).toBe("2026-10-12");
    expect(rangeProblem(defaultRange(limits, now).from, defaultRange(limits, now).to, limits, now)).toBeNull();
  });
  it("names the problem", () => {
    expect(rangeProblem("2026-1-1", "2026-02-01", limits, now)).toBe("format");
    expect(rangeProblem("2026-03-01", "2026-02-01", limits, now)).toBe("order");
    expect(rangeProblem("2024-01-01", "2026-01-01", limits, now)).toBe("too_long");
    expect(rangeProblem("2023-06-01", "2023-07-01", limits, now)).toBe("too_early");
    expect(rangeProblem("2026-11-01", "2026-12-01", limits, now)).toBe("future");
  });
  it("progress is clamped and never NaN", () => {
    expect(progressPct("0.42")).toBe(42);
    expect(progressPct("1")).toBe(100);
    expect(progressPct("1.5")).toBe(100);
    expect(progressPct(null)).toBeNull();
    expect(progressPct("abc")).toBeNull();
  });
});

describe("SSE parser", () => {
  it("returns complete events and keeps the rest", () => {
    const r = parseSse('event: start\ndata: {"a":1}\n\nevent: delta\ndata: {"t":"x"}\n\nevent: del');
    expect(r.events).toEqual([
      { event: "start", data: '{"a":1}' },
      { event: "delta", data: '{"t":"x"}' },
    ]);
    expect(r.rest).toBe("event: del");
  });
  it("handles CRLF, comments, multi-line data and default event name", () => {
    const r = parseSse(": ping\r\n\r\ndata: a\r\ndata: b\r\n\r\n");
    expect(r.events).toEqual([{ event: "message", data: "a\nb" }]);
    expect(r.rest).toBe("");
  });
});
