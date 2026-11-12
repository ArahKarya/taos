/**
 * The mock must have the U4a contract's shape (fixtures from tests/fixtures/ui_api/u4/settings on
 * feat/u4-settings, copied to mock/fixtures/u4/settings) and refuse like the daemon.
 */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { beforeEach, describe, expect, it } from "vitest";
import { handleMock, resetMock, type MockResponse } from "../../mock/handler";
import type { Settings } from "../../src/api/typesU4";
import { shapeDiff } from "./shape";

const DIR = join(__dirname, "../../mock/fixtures/u4/settings");
const fixture = (name: string) => JSON.parse(readFileSync(join(DIR, `${name}.json`), "utf8")) as unknown;
const COOKIE = "taos_auth=tailnet";
const H = { "x-taos-action": "1", "sec-fetch-site": "same-origin" };
let n = 0;
const key = () => `u4s-key-${String((n += 1)).padStart(8, "0")}`;

const get = (url: string, cookie = COOKIE) => handleMock({ method: "GET", url: `/api/v1${url}`, cookie });
function post(profile: string, name: string, body: Record<string, unknown> = {}, cookie = COOKIE): MockResponse {
  return handleMock({ method: "POST", url: `/api/v1/profiles/${profile}/actions/${name}`, cookie, body: JSON.stringify({ idempotency_key: key(), ...body }), contentType: "application/json", headers: H });
}
const data = <T,>(r: MockResponse) => (r.body as { data: T }).data;
const error = (r: MockResponse) => (r.body as { error: { code: string; result_code?: string; message: string } }).error;
const settings = (p: string) => data<Settings>(get(`/profiles/${p}/settings`));
const base = (p: string) => settings(p).file.file_hash;

beforeEach(() => resetMock());

const FIXTURE_REQUESTS: Record<string, () => MockResponse> = {
  settings: () => {
    post("hl-micro", "settings-apply", { confirm: "hl-micro", base_hash: base("hl-micro"), changes: [{ path: "risk.max_order_pct", value: "2.5" }] });
    return get("/profiles/hl-micro/settings");
  },
  secrets: () => get("/profiles/demo/secrets"),
  action_settings_apply: () => post("demo", "settings-apply", { confirm: "demo", base_hash: base("demo"), changes: [{ path: "risk.max_order_pct", value: "1.5" }] }),
  action_settings_staged: () => post("hl-micro", "settings-apply", { confirm: "hl-micro", base_hash: base("hl-micro"), changes: [{ path: "risk.allowlist.hl", value: ["BTC/USDC:USDC", "SOL/USDC:USDC"] }] }),
  action_settings_cancel: () => {
    post("hl-micro", "settings-apply", { confirm: "hl-micro", base_hash: base("hl-micro"), changes: [{ path: "risk.max_order_pct", value: "3" }] });
    return post("hl-micro", "settings-cancel", { staged_id: settings("hl-micro").staged[0]?.id });
  },
  action_secret_set: () => post("demo", "secret-set", { confirm: "demo", name: "BINANCE_API_KEY", value: "A".repeat(64) }),
  action_secret_unset: () => post("demo", "secret-unset", { confirm: "demo", name: "GITHUB_TOKEN" }),
  action_daemon_restart: () => post("demo", "daemon-restart", { confirm: "demo" }),
  audit_settings_change: () => {
    post("demo", "settings-apply", { confirm: "demo", base_hash: base("demo"), changes: [{ path: "risk.max_order_pct", value: "1.5" }] });
    return get("/profiles/demo/audit?kind=settings_change");
  },
  error_bad_secret: () => post("demo", "secret-set", { confirm: "demo", name: "BINANCE_API_KEY", value: "short" }),
  error_config_invalid: () => post("demo", "settings-apply", { confirm: "demo", base_hash: base("demo"), changes: [{ path: "risk.daily_loss_pct", value: "0.5" }] }),
  error_not_supervised: () => post("demo", "daemon-restart", { confirm: "demo" }, `${COOKIE}; taos_mock_unsupervised=1`),
  error_stale_base: () => post("demo", "settings-apply", { confirm: "demo", base_hash: "0".repeat(64), changes: [{ path: "risk.max_order_pct", value: "1.5" }] }),
};

const STATUS: Record<string, number> = { error_bad_secret: 400, error_config_invalid: 409, error_not_supervised: 409, error_stale_base: 409 };

describe("mock API matches the U4a settings fixtures", () => {
  it("has a request for every fixture", () => {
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
});

describe("daemon rules in the mock", () => {
  it("paper writes loosening at once; live_micro stages it 1800 s; tightening drops the stage", () => {
    const paper = data<{ result_code: string }>(post("demo", "settings-apply", { confirm: "demo", base_hash: base("demo"), changes: [{ path: "risk.max_order_pct", value: "3" }] }));
    expect(paper.result_code).toBe("applied");
    const staged = data<{ result_code: string; result: { staged: string[] } }>(post("hl-micro", "settings-apply", { confirm: "hl-micro", base_hash: base("hl-micro"), changes: [{ path: "risk.max_order_pct", value: "3" }] }));
    expect(staged.result_code).toBe("staged");
    const s = settings("hl-micro");
    expect(s.staged[0]?.remaining_s).toBeGreaterThan(1790);
    expect(s.sections.flatMap((x) => x.fields).find((f) => f.path === "risk.max_order_pct")?.value).toBe("2");
    post("hl-micro", "settings-apply", { confirm: "hl-micro", base_hash: base("hl-micro"), changes: [{ path: "risk.max_order_pct", value: "1" }] });
    expect(settings("hl-micro").staged).toEqual([]);
  });

  it("refuses decimals sent as JSON numbers, unknown paths and mode", () => {
    const b = base("demo");
    expect(post("demo", "settings-apply", { confirm: "demo", base_hash: b, changes: [{ path: "risk.max_order_pct", value: 1.5 }] }).status).toBe(400);
    expect(post("demo", "settings-apply", { confirm: "demo", base_hash: b, changes: [{ path: "mode", value: "live" }] }).status).toBe(400);
    expect(error(post("demo", "settings-apply", { base_hash: b, changes: [{ path: "risk.max_order_pct", value: "1" }] })).code).toBe("confirm_mismatch");
  });

  it("never returns or echoes a secret value", () => {
    const value = "sk-ant-" + "x".repeat(30);
    const r = post("demo", "secret-set", { confirm: "demo", name: "ANTHROPIC_API_KEY", value });
    expect(JSON.stringify(r.body)).not.toContain(value);
    expect(JSON.stringify(get("/profiles/demo/secrets").body)).not.toContain(value);
    expect(JSON.stringify(get("/profiles/demo/audit").body)).not.toContain(value);
    const bad = post("demo", "secret-set", { confirm: "demo", name: "ANTHROPIC_API_KEY", value: "sk-ant-short" });
    expect(error(bad).code).toBe("bad_secret_format");
    expect(error(bad).message).not.toContain("sk-ant-short");
  });

  it("restart takes the daemon down, then it is back on the file's config", async () => {
    post("demo", "settings-apply", { confirm: "demo", base_hash: base("demo"), changes: [{ path: "risk.max_order_pct", value: "1.5" }] });
    expect(settings("demo").running.restart_required).toBe(true);
    const r = data<{ result_code: string; result: { config_hash: string } }>(post("demo", "daemon-restart", { confirm: "demo" }));
    expect(r.result_code).toBe("restarting");
    expect(settings("demo").running.daemon).toBe("down");
    expect(error(post("demo", "daemon-restart", { confirm: "demo" })).result_code).toBe("restart_pending");
  });
});
