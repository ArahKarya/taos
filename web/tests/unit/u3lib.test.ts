import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { actorFrom } from "../../src/actions/actor";
import { pollTurn } from "../../src/actions/chatPoll";
import { activeTrigger, isLossLimit } from "../../src/actions/killSpecs";
import type { KillEvent } from "../../src/api/types";
import type { ActionsInfo, ChatTurn } from "../../src/api/typesU3";
import { cannotActText, errorText, outcomeText, u3 } from "../../src/i18n/u3";
import { defaultRange, fmtDuration, formProblem } from "../../src/lib/backtest";
import { ACTION_POLICY, confirmFields, confirmMatches, policyFor, reasonOk, submitBlock, type ActionKind, type SubmitState } from "../../src/lib/confirm";
import { keepKeyAfter, newIdempotencyKey } from "../../src/lib/idempotency";

const FIX = join(__dirname, "../../mock/fixtures/u3");
const fixture = <T,>(name: string) => (JSON.parse(readFileSync(join(FIX, `${name}.json`), "utf8")) as { data: T }).data;

const base: SubmitState = { policy: ACTION_POLICY.kill, profile: "live", typed: "live", reason: "", pending: false, canAct: true, done: false };

describe("confirmation policy", () => {
  it("matches the server's declaration in actions.json exactly", () => {
    const info = fixture<ActionsInfo>("actions");
    for (const m of info.actions) {
      if (m.name === "chat") continue;
      const p = ACTION_POLICY[m.name as ActionKind];
      expect(p, m.name).toBeDefined();
      expect(p.typed, m.name).toBe(m.confirm);
      expect(p.reason, m.name).toBe(m.reason_required);
    }
  });

  it("takes the stricter of local and server rules", () => {
    expect(policyFor("pipeline-run", [{ name: "pipeline-run", confirm: true, reason_required: true, rate_limit: { limit: 1, window_s: 1 } }])).toMatchObject({ typed: true, reason: true });
    expect(policyFor("kill", [{ name: "kill", confirm: false, reason_required: false, rate_limit: { limit: 1, window_s: 1 } }])).toMatchObject({ typed: true });
    expect(policyFor("kill", undefined)).toBe(ACTION_POLICY.kill);
  });

  it("risk-increasing actions always need the typed name", () => {
    for (const [k, p] of Object.entries(ACTION_POLICY)) if (p.risk === "increase") expect(p.typed, k).toBe(true);
    expect(ACTION_POLICY.resume.reason).toBe(true);
  });

  it("matches the profile name exactly, forgiving surrounding spaces only", () => {
    expect(confirmMatches("live", "live")).toBe(true);
    expect(confirmMatches("  live ", "live")).toBe(true);
    expect(confirmMatches("Live", "live")).toBe(false);
    expect(confirmMatches("live_micro", "live")).toBe(false);
    expect(confirmMatches("", "")).toBe(false);
  });

  it("reason follows the server rule (1..500, no control characters)", () => {
    expect(reasonOk("")).toBe(false);
    expect(reasonOk("   ")).toBe(false);
    expect(reasonOk("ok")).toBe(true);
    expect(reasonOk("x".repeat(501))).toBe(false);
    expect(reasonOk("bad\u0007bell")).toBe(false);
    expect(reasonOk("line\nbreak")).toBe(true);
  });

  it("explains why the button is disabled, most fundamental reason first", () => {
    expect(submitBlock(base)).toBeNull();
    expect(submitBlock({ ...base, canAct: false, typed: "" })).toBe("cannot_act");
    expect(submitBlock({ ...base, done: true, pending: true })).toBe("done");
    expect(submitBlock({ ...base, pending: true })).toBe("pending");
    expect(submitBlock({ ...base, typed: "liv" })).toBe("confirm");
    expect(submitBlock({ ...base, policy: ACTION_POLICY.resume })).toBe("reason");
    expect(submitBlock({ ...base, policy: ACTION_POLICY.resume, reason: "checked" })).toBeNull();
    expect(submitBlock({ ...base, policy: ACTION_POLICY["pipeline-run"], typed: "" })).toBeNull();
  });

  it("sends only the keys the server schema allows", () => {
    expect(confirmFields(ACTION_POLICY.kill, "demo", "ignored")).toEqual({ confirm: "demo" });
    expect(confirmFields(ACTION_POLICY.resume, "demo", " ok now ")).toEqual({ confirm: "demo", reason: "ok now" });
    expect(confirmFields(ACTION_POLICY["strategy-pause"], "demo", "x")).toEqual({});
    expect(confirmFields(ACTION_POLICY["strategy-unpause"], "demo", "x")).toEqual({ confirm: "demo" });
  });
});

describe("idempotency keys", () => {
  it("are unique and match the server pattern [A-Za-z0-9_-]{16,64}", () => {
    const keys = new Set(Array.from({ length: 200 }, () => newIdempotencyKey()));
    expect(keys.size).toBe(200);
    for (const k of keys) expect(k).toMatch(/^[A-Za-z0-9_-]{16,64}$/);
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

  it("is kept only while the outcome is unknown or nothing ran yet", () => {
    expect(keepKeyAfter(0, "network")).toBe(true);
    expect(keepKeyAfter(503, "daemon_unavailable")).toBe(true);
    expect(keepKeyAfter(409, "in_progress")).toBe(true);
    expect(keepKeyAfter(409, "busy")).toBe(true);
    expect(keepKeyAfter(409, "refused")).toBe(false);
    expect(keepKeyAfter(409, "idempotency_conflict")).toBe(false);
    expect(keepKeyAfter(400, "confirm_mismatch")).toBe(false);
    expect(keepKeyAfter(403, "not_operator")).toBe(false);
  });
});

describe("U3 text by code", () => {
  it("every act_reason of the contract has its own sentence", () => {
    for (const c of ["token_mode", "not_privilege_separated", "identity_unavailable", "tagged_node", "no_operators_configured", "not_operator", "node_not_allowed", "daemon_no_ui_socket", "daemon_down", "daemon_actions_off", "chat_unavailable", "chat_trade_tools_disabled"]) {
      expect(u3.cannotAct[c], c).toBeTruthy();
      expect(cannotActText(c)).toBe(u3.cannotAct[c]);
      // A 403/503 with that code is translated too (never the generic fallback).
      expect(errorText(c)).not.toContain(c);
    }
    expect(cannotActText("brand_new")).toContain("brand_new");
    expect(cannotActText(null)).toContain("cannot_act");
  });

  it("every error code of the contract is translated; unknown codes keep the code", () => {
    for (const c of ["missing_action_header", "forbidden", "confirm_mismatch", "reason_required", "idempotency_conflict", "in_progress", "busy", "mode_not_allowed", "daemon_unavailable", "daemon_no_ui_socket", "rate_limited", "bad_request", "unsupported_media_type", "payload_too_large"]) {
      expect(u3.errors[c], c).toBeTruthy();
    }
    expect(errorText("brand_new")).toContain("brand_new");
  });

  it("a refusal is translated by its result_code", () => {
    for (const c of ["unknown_venue", "not_active", "not_paused", "unknown_pipeline", "pipeline_disabled", "pipeline_running", "template_error", "job_running", "proposal_not_pending", "check_mismatch", "chat_unavailable", "agent_busy", "llm_budget"]) {
      expect(errorText("refused", c)).toBe(u3.refused[c]);
    }
    expect(errorText("refused", "future_rule")).toContain("future_rule");
  });

  it("every success result_code of the contract is translated per action", () => {
    const pairs: [string, string][] = [
      ["kill", "kill_on"], ["panic", "panic_on"], ["resume", "resumed"], ["resume", "nothing_to_resume"], ["strategy-pause", "paused"], ["strategy-unpause", "unpaused"],
      ["pipeline-run", "queued"], ["backtest", "queued"], ["backtest-cancel", "cancelled"], ["backtest-cancel", "not_running"], ["memory-accept", "accepted"], ["memory-reject", "rejected"], ["chat", "queued"], ["chat-new", "reset"],
    ];
    for (const [a, c] of pairs) expect(outcomeText(a, c), `${a}:${c}`).toBe(u3.outcome[`${a}:${c}`]);
    expect(outcomeText("kill", "odd")).toContain("odd");
  });

  it("every code the mock server can answer is translated", () => {
    const src = readFileSync(join(__dirname, "../../mock/u3.ts"), "utf8");
    const errors = [...src.matchAll(/err\(\d{3}, "([a-z_]+)"/g)].map((m) => m[1] as string);
    const refusals = [...src.matchAll(/refused\(id, "([a-z_]+)"/g)].map((m) => m[1] as string);
    expect(errors.length).toBeGreaterThan(5);
    for (const c of new Set(errors)) if (c !== "refused") expect(u3.errors[c] ?? u3.cannotAct[c], c).toBeTruthy();
    for (const c of new Set(refusals)) expect(u3.refused[c], c).toBeTruthy();
  });
});

describe("acting identity", () => {
  const session = fixture<Record<string, unknown>>("session");
  const info = fixture<ActionsInfo>("actions");
  it("acts with the fixture session and actions", () => {
    expect(actorFrom(session, info)).toMatchObject({ canAct: true, reasonCode: null, chat: { available: true } });
    expect(actorFrom(session, info).identity?.node).toBe("alice-phone");
  });
  it("names the first reason it cannot act", () => {
    expect(actorFrom(undefined).loading).toBe(true);
    expect(actorFrom({ ...session, can_act: false, act_reason: "not_privilege_separated" }, info).reasonCode).toBe("not_privilege_separated");
    expect(actorFrom({ ...session, auth: "token", can_act: false, act_reason: null }).reasonCode).toBe("token_mode");
    expect(actorFrom({ ...session, identity: null }).reasonCode).toBe("identity_unavailable");
    expect(actorFrom(session, { ...info, available: false, reason: "daemon_no_ui_socket" })).toMatchObject({ canAct: false, reasonCode: "daemon_no_ui_socket", chat: { available: false } });
    expect(actorFrom({ auth: "tailnet" }).canAct).toBe(false);
  });
});

describe("kill history rule", () => {
  const ev = (o: Partial<KillEvent>): KillEvent => ({ id: "k", scope: "venue", venue: "hl", mode: "kill", action: "on", trigger: "R15", actor: "risk", at: "2026-11-12T10:00:00Z", ...o });
  it("the newest event of the scope tells what set the active kill", () => {
    expect(activeTrigger([ev({}), ev({ action: "off" })], "hl")?.trigger).toBe("R15");
    expect(activeTrigger([ev({ action: "off" }), ev({})], "hl")).toBeNull();
    expect(activeTrigger([ev({})], null)).toBeNull();
    expect(activeTrigger([ev({ scope: "global", venue: null, trigger: "operator" })], null)?.trigger).toBe("operator");
    expect(isLossLimit("R16")).toBe(true);
    expect(isLossLimit("operator")).toBe(false);
  });
});

describe("backtest form", () => {
  const now = Date.parse("2026-11-12T10:00:00Z");
  const f = { mode: "run" as const, from: "2026-08-13", to: "2026-11-11", train: "90d", test: "30d" };
  it("default range ends yesterday", () => {
    expect(defaultRange(now)).toEqual({ from: "2026-08-13", to: "2026-11-11" });
    expect(formProblem({ ...f, ...defaultRange(now) }, now)).toBeNull();
  });
  it("names the problem like the server would", () => {
    expect(formProblem({ ...f, from: "2026-1-1" }, now)).toBe("format");
    expect(formProblem({ ...f, from: "2026-11-11" }, now)).toBe("order");
    expect(formProblem({ ...f, to: "2026-12-01" }, now)).toBe("future");
    expect(formProblem({ ...f, from: "2025-01-01" }, now)).toBe("too_long");
    expect(formProblem({ ...f, from: "2023-01-01", to: "2023-06-01" }, now)).toBe("too_old");
    expect(formProblem({ ...f, mode: "walkforward", train: "90" }, now)).toBe("span");
    expect(formProblem({ ...f, mode: "walkforward" }, now)).toBeNull();
  });
  it("formats durations", () => {
    expect(fmtDuration(9)).toBe("9s");
    expect(fmtDuration(191)).toBe("3m 11s");
    expect(fmtDuration(null)).toBe("-");
  });
});

describe("chat long-poll", () => {
  const turn = (status: string): ChatTurn => ({ id: "t", status, login: null, node: null, prompt: "p", reply: status === "done" ? "r" : null, session_id: null, created_at: "", finished_at: null });
  it("polls until the turn is no longer pending, without a busy loop", async () => {
    const answers = [turn("pending"), turn("pending"), turn("done")];
    let calls = 0;
    const t0 = Date.now();
    const r = await pollTurn(() => Promise.resolve(answers[calls++] as ChatTurn), "t", new AbortController().signal, undefined, 1, 20);
    expect(r?.status).toBe("done");
    expect(calls).toBe(3);
    expect(Date.now() - t0).toBeGreaterThanOrEqual(35);
  });
  it("stops when aborted and gives up after repeated errors", async () => {
    const ctrl = new AbortController();
    ctrl.abort();
    expect(await pollTurn(() => Promise.resolve(turn("pending")), "t", ctrl.signal)).toBeNull();
    await expect(pollTurn(() => Promise.reject(new Error("down")), "t", new AbortController().signal, undefined, 1)).rejects.toThrow("down");
  });
});
