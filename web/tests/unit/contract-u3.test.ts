/**
 * The mock must have the U3 contract's shape: same keys and JSON types as the fixtures copied
 * from tests/fixtures/ui_api/u3 (feat/u3-api) into mock/fixtures/u3, for every read endpoint,
 * every action response and every error fixture; and it must refuse like the server.
 */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { beforeEach, describe, expect, it } from "vitest";
import { handleMock, resetMock, type MockResponse } from "../../mock/handler";
import { shapeDiff } from "./shape";

const DIR = join(__dirname, "../../mock/fixtures/u3");
const fixture = (name: string) => JSON.parse(readFileSync(join(DIR, `${name}.json`), "utf8")) as unknown;
const COOKIE = "taos_auth=tailnet";
const H = { "x-taos-action": "1", "sec-fetch-site": "same-origin" };
let n = 0;
const key = () => `test-key-${String((n += 1)).padStart(8, "0")}`;

const get = (url: string, cookie = COOKIE) => handleMock({ method: "GET", url: `/api/v1${url}`, cookie });
function post(name: string, body: Record<string, unknown> = {}, opts: { headers?: Record<string, string>; cookie?: string; profile?: string } = {}): MockResponse {
  return handleMock({
    method: "POST",
    url: `/api/v1/profiles/${opts.profile ?? "demo"}/actions/${name}`,
    cookie: opts.cookie ?? COOKIE,
    body: JSON.stringify({ idempotency_key: key(), ...body }),
    contentType: "application/json",
    headers: opts.headers ?? H,
  });
}
const data = <T,>(r: MockResponse) => (r.body as { data: T }).data;

beforeEach(() => resetMock());

const FIXTURE_REQUESTS: Record<string, () => MockResponse> = {
  session: () => get("/session"),
  actions: () => get("/profiles/demo/actions"),
  backtests: () => get("/profiles/demo/backtests"),
  backtest: () => get(`/profiles/demo/backtests/${data<{ id: string }[]>(get("/profiles/demo/backtests"))[0]?.id ?? ""}`),
  memory_proposals: () => get("/profiles/demo/agent/memory/proposals"),
  chat_turns: () => get("/profiles/demo/chat/turns"),
  chat_turn: () => get(`/profiles/demo/chat/turns/${data<{ id: string }[]>(get("/profiles/demo/chat/turns"))[0]?.id ?? ""}`),
  audit_web_action: () => {
    post("kill", { confirm: "demo" });
    return get("/profiles/demo/audit?kind=web_action");
  },
  action_kill: () => post("kill", { confirm: "demo" }),
  action_panic: () => post("panic", { confirm: "demo", venue: "paper" }),
  action_resume: () => {
    post("kill", { confirm: "demo" });
    return post("resume", { confirm: "demo", reason: "checked" });
  },
  action_strategy_pause: () => post("strategy-pause", { strategy: "momentum" }),
  action_strategy_unpause: () => {
    post("strategy-pause", { strategy: "momentum" });
    return post("strategy-unpause", { strategy: "momentum", confirm: "demo" });
  },
  action_pipeline_run: () => post("pipeline-run", { pipeline: "scan-brief" }),
  action_backtest: () => post("backtest", { strategy: "momentum", mode: "run", from: "2026-08-01", to: "2026-11-01" }),
  action_backtest_cancel: () => {
    const job = data<{ result: { job_id: string } }>(post("backtest", { strategy: "momentum", mode: "run", from: "2026-08-01", to: "2026-11-01" })).result.job_id;
    return post("backtest-cancel", { job_id: job });
  },
  action_memory_accept: () => post("memory-accept", { proposal_id: 4, check: "a1b2c3" }),
  action_memory_reject: () => post("memory-reject", { proposal_id: 4 }),
  action_chat: () => post("chat", { text: "halo" }),
  action_chat_new: () => post("chat-new"),
  error_confirm_mismatch: () => post("kill", { confirm: "dem" }),
  error_missing_action_header: () => post("kill", { confirm: "demo" }, { headers: {} }),
  error_not_operator: () => post("kill", { confirm: "demo" }, { cookie: `${COOKIE}; taos_act=off` }),
  error_refused: () => post("strategy-unpause", { strategy: "momentum", confirm: "demo" }),
  error_daemon_no_ui_socket: () => post("kill", { confirm: "demo" }, { cookie: `${COOKIE}; taos_daemon_ui=off` }),
  error_idempotency_conflict: () => {
    const body = (b: Record<string, unknown>) => JSON.stringify({ idempotency_key: "same-key-0000000001", ...b });
    const req = (b: Record<string, unknown>) => handleMock({ method: "POST", url: "/api/v1/profiles/demo/actions/kill", cookie: COOKIE, body: body(b), contentType: "application/json", headers: H });
    req({ confirm: "demo" });
    return req({ confirm: "demo", venue: "paper" });
  },
};

const STATUS: Record<string, number> = {
  error_confirm_mismatch: 400,
  error_missing_action_header: 403,
  error_not_operator: 403,
  error_refused: 409,
  error_daemon_no_ui_socket: 503,
  error_idempotency_conflict: 409,
};

describe("mock API matches the U3 contract fixtures", () => {
  it("has a request for every U3 fixture", () => {
    const names = readdirSync(DIR).filter((f) => f.endsWith(".json")).map((f) => f.replace(/\.json$/, ""));
    expect(names.sort()).toEqual(Object.keys(FIXTURE_REQUESTS).sort());
  });

  for (const [name, req] of Object.entries(FIXTURE_REQUESTS)) {
    it(`${name} has the fixture's shape`, () => {
      const res = req();
      expect(res.status).toBe(STATUS[name] ?? 200);
      expect(shapeDiff(fixture(name), res.body)).toEqual([]);
    });
  }

  it("the U1 session fixtures now include identity, can_act and act_reason", () => {
    const s = data<Record<string, unknown>>(get("/session"));
    expect(Object.keys(s)).toEqual(expect.arrayContaining(["identity", "can_act", "act_reason"]));
  });

  it("refuses like the server: token mode, cross-site, unknown keys, bad key, reason, sweep", () => {
    expect((post("kill", { confirm: "demo" }, { cookie: "taos_auth=token" }).body as { error: { code: string } }).error.code).toMatch(/token_mode|unauthorized/);
    expect(post("kill", { confirm: "demo" }, { headers: { ...H, "sec-fetch-site": "cross-site" } }).status).toBe(403);
    expect(post("kill", { confirm: "demo", reason: "not allowed for kill" }).status).toBe(400);
    expect(handleMock({ method: "POST", url: "/api/v1/profiles/demo/actions/kill", cookie: COOKIE, body: JSON.stringify({ idempotency_key: "short", confirm: "demo" }), contentType: "application/json", headers: H }).status).toBe(400);
    expect(post("kill", { confirm: "demo" }, { headers: H }).status).toBe(200);
    expect((post("resume", { confirm: "demo", reason: " " }).body as { error: { code: string } }).error.code).toBe("reason_required");
    expect((post("backtest", { strategy: "momentum", mode: "sweep", from: "2026-01-01", to: "2026-02-01" }).body as { error: { code: string } }).error.code).toBe("mode_not_allowed");
    expect(post("nope").status).toBe(404);
    expect(handleMock({ method: "POST", url: "/api/v1/profiles/demo/actions/kill", cookie: COOKIE, body: "{}", contentType: "text/plain", headers: H }).status).toBe(415);
  });

  it("same key + same body replays (nothing runs twice)", () => {
    const req = () => handleMock({ method: "POST", url: "/api/v1/profiles/demo/actions/kill", cookie: COOKIE, body: JSON.stringify({ idempotency_key: "replay-key-00000001", confirm: "demo" }), contentType: "application/json", headers: H });
    const a = data<{ action_id: string; replayed: boolean }>(req());
    const b = data<{ action_id: string; replayed: boolean }>(req());
    expect(a.replayed).toBe(false);
    expect(b).toMatchObject({ replayed: true, action_id: a.action_id });
    expect(data<unknown[]>(get("/profiles/demo/kill-switch")).length).toBeGreaterThan(0);
  });
});
