/**
 * A1 contract: mock/fixtures/a1 are byte-identical copies of the backend fixtures in
 * tests/fixtures/ui_api/a1 (like u5). The mock answers with the same shapes, codes and rate class,
 * and its `autopilot` settings group equals the group the real `/settings` handler emits
 * (settings_autopilot.json is generated from src/taos/settings/fields.py by a Python test).
 */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { beforeEach, describe, expect, it } from "vitest";
import { handleMock, resetMock, type MockResponse } from "../../mock/handler";
import type { Autopilot } from "../../src/api/typesA1";
import type { Settings, SettingsField } from "../../src/api/typesU4";
import { shapeDiff } from "./shape";

const DIR = join(__dirname, "../../mock/fixtures/a1");
const BACKEND = join(__dirname, "../../../tests/fixtures/ui_api/a1");
const fixture = (name: string) => JSON.parse(readFileSync(join(DIR, `${name}.json`), "utf8")) as unknown;
const COOKIE = "taos_auth=tailnet";
const H = { "x-taos-action": "1", "sec-fetch-site": "same-origin" };
let n = 0;
const key = () => `a1-test-key-${String((n += 1)).padStart(8, "0")}`;

const get = (url: string, cookie = COOKIE) => handleMock({ method: "GET", url: `/api/v1${url}`, cookie });
const off = (profile: string, body: Record<string, unknown> = { confirm: profile }, cookie = COOKIE): MockResponse =>
  handleMock({ method: "POST", url: `/api/v1/profiles/${profile}/actions/autopilot-off`, cookie, body: JSON.stringify({ idempotency_key: key(), ...body }), contentType: "application/json", headers: H });
const runNow = (profile: string, body: Record<string, unknown> = { confirm: profile }, cookie = COOKIE): MockResponse =>
  handleMock({ method: "POST", url: `/api/v1/profiles/${profile}/actions/autopilot-run-now`, cookie, body: JSON.stringify({ idempotency_key: key(), ...body }), contentType: "application/json", headers: H });
const data = <T,>(r: MockResponse) => (r.body as { data: T }).data;
const errorOf = (r: MockResponse) => (r.body as { error: { code: string; result_code?: string } }).error;
const group = (profile: string) => data<Settings>(get(`/profiles/${profile}/settings`)).sections.find((x) => x.key === "autopilot");

beforeEach(() => resetMock());

const FIXTURE_REQUESTS: Record<string, () => MockResponse> = {
  autopilot: () => get("/profiles/demo/autopilot"),
  autopilot_off: () => off("demo"),
  autopilot_run_now: () => runNow("demo"),
};

describe("A1 fixtures", () => {
  it("mock/fixtures/a1 are identical copies of tests/fixtures/ui_api/a1", () => {
    const names = readdirSync(BACKEND).filter((f) => f.endsWith(".json")).sort();
    expect(readdirSync(DIR).filter((f) => f.endsWith(".json")).sort()).toEqual(names);
    for (const name of names) expect(readFileSync(join(DIR, name), "utf8"), name).toBe(readFileSync(join(BACKEND, name), "utf8"));
  });

  it("has a request for every read/action fixture", () => {
    const names = readdirSync(DIR).filter((f) => f.endsWith(".json") && f !== "settings_autopilot.json").map((f) => f.replace(/\.json$/, ""));
    expect(names.sort()).toEqual(Object.keys(FIXTURE_REQUESTS).sort());
  });

  for (const [name, req] of Object.entries(FIXTURE_REQUESTS)) {
    it(`${name} has the fixture's shape`, () => {
      const res = req();
      expect(res.status).toBe(200);
      expect(shapeDiff(fixture(name), res.body)).toEqual([]);
    });
  }

  it("the fixture shows a restart system row, and so does the mock", () => {
    const rows = (fixture("autopilot") as { data: Autopilot }).data.decisions;
    expect(rows.find((d) => d.action === "restart")).toMatchObject({ verdict: "applied", strategy: null, params: null });
    const mock = data<Autopilot>(get("/profiles/demo/autopilot")).decisions;
    expect(new Set(mock.map((d) => d.action))).toEqual(new Set(["restart", "tune", "backtest", "activate", "pause", "hold", "invalid_output", "skip"]));
    expect(mock.find((d) => d.action === "restart")).toMatchObject({ verdict: "applied", strategy: null, params: null });
  });
});

describe("autopilot settings group = the real field table", () => {
  const META: (keyof SettingsField)[] = ["path", "label", "kind", "unit", "min", "max", "choices", "description", "direction", "limit_kind", "apply", "default"];
  const meta = (f: SettingsField) => Object.fromEntries(META.map((k) => [k, f[k]]));
  const expected = fixture("settings_autopilot") as { key: string; title: string; fields: SettingsField[] };

  it("same section key, title, paths, labels, units, bounds, limit_kind, directions, defaults", () => {
    for (const profile of ["demo", "spot-live"]) {
      const g = group(profile);
      expect(g?.key).toBe(expected.key);
      expect(g?.title).toBe(expected.title);
      expect(g?.fields.map(meta)).toEqual(expected.fields.map(meta));
      expect(shapeDiff(expected, g)).toEqual([]);
    }
  });

  it("enabled follows the mock config.yaml; the rest show the defaults", () => {
    const demo = group("demo")?.fields ?? [];
    expect(demo[0]).toMatchObject({ path: "autopilot.enabled", direction: "true_loosens", value: true, in_file: true });
    expect(group("spot-live")?.fields[0]?.value).toBe(false);
    for (const f of demo.slice(1)) expect(f.value).toEqual(f.default);
  });
});

describe("A1 mock behaviour", () => {
  it("covers off/on/halted, every verdict, newest first, at most 50", () => {
    const on = data<Autopilot>(get("/profiles/demo/autopilot"));
    expect(on.state).toBe("on");
    expect(on.reason).toBe("enabled in config.yaml");
    expect(on.next_cycle_at).not.toBeNull();
    expect(new Set(on.decisions.map((d) => d.verdict))).toEqual(new Set(["applied", "rejected", "skipped", "failed"]));
    const ats = on.decisions.map((d) => d.at);
    expect([...ats].sort().reverse()).toEqual(ats);
    expect(on.decisions.length).toBeLessThanOrEqual(50);
    for (const d of on.decisions.filter((x) => x.detail && x.action !== "invalid_output")) expect(d.detail).toMatch(/^([a-z_-]+: |hold$)/);
    const halted = data<Autopilot>(get("/profiles/hl-micro/autopilot"));
    expect(halted.state).toBe("halted");
    expect(halted.reason).toMatch(/^daily_loss: daily loss/);
    expect(halted.decisions[0]?.action).toBe("halt");
    expect(halted.next_cycle_at).toBeNull();
    expect(data<Autopilot>(get("/profiles/spot-live/autopilot")).state).toBe("off");
  });

  it("an older daemon answers 404; the error scenario 503", () => {
    expect(get("/profiles/hl-shadow/autopilot").status).toBe(404);
    expect(get("/profiles/demo/autopilot", `${COOKIE}; taos_mock_autopilot=na`).status).toBe(404);
    expect(get("/profiles/demo/autopilot", `${COOKIE}; taos_mock=error`).status).toBe(503);
  });

  it("autopilot-off: 400 confirm_mismatch without the typed name, no extra keys", () => {
    for (const r of [off("demo", {}), off("demo", { confirm: "x" })]) {
      expect(r.status).toBe(400);
      expect(errorOf(r).code).toBe("confirm_mismatch");
    }
    expect(errorOf(off("demo", { confirm: "demo", strategy: "momentum" })).code).toBe("bad_request");
  });

  it("autopilot-off: turned_off, then already_off (both 200 done) and an off system row", () => {
    const first = off("demo");
    expect(first.status).toBe(200);
    expect(data<{ result_code: string; result: { previous: string } }>(first)).toMatchObject({ result_code: "turned_off", result: { previous: "on" } });
    const after = data<Autopilot>(get("/profiles/demo/autopilot"));
    expect(after.state).toBe("off");
    expect(after.next_cycle_at).toBeNull();
    expect(after.decisions[0]).toMatchObject({ action: "off", verdict: "applied" });
    const again = off("demo");
    expect(again.status).toBe(200);
    expect(data<{ result_code: string }>(again).result_code).toBe("already_off");
    expect(data<{ result_code: string }>(off("hl-micro")).result_code).toBe("turned_off");
  });

  it("autopilot-off uses the backend rate class `control` (20 per 60 s)", () => {
    const actions = data<{ actions: { name: string; rate_limit: { limit: number; window_s: number } }[] }>(get("/profiles/demo/actions")).actions;
    expect(actions.find((a) => a.name === "autopilot-off")?.rate_limit).toEqual({ limit: 20, window_s: 60 });
  });

  it("autopilot-run-now: typed, no extra keys; requested, then too_soon; a run_now row; state unchanged", () => {
    expect(errorOf(runNow("demo", {})).code).toBe("confirm_mismatch");
    expect(errorOf(runNow("demo", { confirm: "demo", interval_minutes: 60 })).code).toBe("bad_request");
    expect(data<Autopilot>(get("/profiles/demo/autopilot")).run_now).toEqual({ allowed: true, code: null, available_at: null });
    const first = runNow("demo");
    expect(first.status).toBe(200);
    expect(data<{ result_code: string; result: { next_cycle_at: string } }>(first).result_code).toBe("requested");
    const after = data<Autopilot>(get("/profiles/demo/autopilot"));
    expect(after.state).toBe("on");
    expect(after.decisions[0]).toMatchObject({ action: "run_now", verdict: "applied" });
    expect(after.run_now).toMatchObject({ allowed: false, code: "too_soon" });
    const again = runNow("demo");
    expect(again.status).toBe(409);
    expect(errorOf(again)).toMatchObject({ code: "refused", result_code: "too_soon" });
  });

  it("autopilot-run-now never re-arms: halted/off answer 409 autopilot_not_on and stay as they were", () => {
    for (const forced of ["halted", "off"]) {
      const cookie = `${COOKIE}; taos_mock_autopilot=${forced}`;
      const before = data<Autopilot>(get("/profiles/demo/autopilot", cookie));
      expect(before.run_now).toMatchObject({ allowed: false, code: "autopilot_not_on" });
      const r = runNow("demo", { confirm: "demo" }, cookie);
      expect(r.status).toBe(409);
      expect(errorOf(r).result_code).toBe("autopilot_not_on");
      expect(data<Autopilot>(get("/profiles/demo/autopilot", cookie))).toEqual(before);
    }
  });

  it("autopilot-run-now uses the backend rate class `control` (20 per 60 s)", () => {
    const actions = data<{ actions: { name: string; rate_limit: { limit: number; window_s: number } }[] }>(get("/profiles/demo/actions")).actions;
    expect(actions.find((a) => a.name === "autopilot-run-now")?.rate_limit).toEqual({ limit: 20, window_s: 60 });
  });

  it("there is no action to turn the autopilot on", () => {
    const r = handleMock({ method: "POST", url: "/api/v1/profiles/demo/actions/autopilot-on", cookie: COOKIE, body: JSON.stringify({ idempotency_key: key(), confirm: "demo" }), contentType: "application/json", headers: H });
    expect(r.status).toBe(404);
  });
});
