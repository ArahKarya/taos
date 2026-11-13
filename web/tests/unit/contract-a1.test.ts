/**
 * The mock must have the A1 shapes assumed in mock/fixtures/a1 (written from
 * docs/specs/A1-autopilot.md §5 before the backend fixtures exist; replace them with
 * tests/fixtures/ui_api/a1 once the daemon ships them) and refuse like the U3 framework.
 */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { beforeEach, describe, expect, it } from "vitest";
import { handleMock, resetMock, type MockResponse } from "../../mock/handler";
import type { Autopilot } from "../../src/api/typesA1";
import type { Settings } from "../../src/api/typesU4";
import { shapeDiff } from "./shape";

const DIR = join(__dirname, "../../mock/fixtures/a1");
const fixture = (name: string) => JSON.parse(readFileSync(join(DIR, `${name}.json`), "utf8")) as unknown;
const COOKIE = "taos_auth=tailnet";
const H = { "x-taos-action": "1", "sec-fetch-site": "same-origin" };
let n = 0;
const key = () => `a1-test-key-${String((n += 1)).padStart(8, "0")}`;

const get = (url: string, cookie = COOKIE) => handleMock({ method: "GET", url: `/api/v1${url}`, cookie });
const off = (profile: string, body: Record<string, unknown> = { confirm: profile }, cookie = COOKIE): MockResponse =>
  handleMock({ method: "POST", url: `/api/v1/profiles/${profile}/actions/autopilot-off`, cookie, body: JSON.stringify({ idempotency_key: key(), ...body }), contentType: "application/json", headers: H });
const data = <T,>(r: MockResponse) => (r.body as { data: T }).data;
const errorOf = (r: MockResponse) => (r.body as { error: { code: string; result_code?: string } }).error;

beforeEach(() => resetMock());

const FIXTURE_REQUESTS: Record<string, () => MockResponse> = {
  autopilot_on: () => get("/profiles/demo/autopilot"),
  autopilot_halted: () => get("/profiles/hl-micro/autopilot"),
  autopilot_off: () => get("/profiles/spot-live/autopilot"),
  action_autopilot_off: () => off("demo"),
  error_already_off: () => off("demo", { confirm: "demo" }, `${COOKIE}; taos_mock_autopilot=halted`),
};
const STATUS: Record<string, number> = { error_already_off: 409 };

describe("mock API matches the A1 fixtures", () => {
  it("has a request for every A1 fixture", () => {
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

describe("A1 mock behaviour", () => {
  it("covers off/on/halted with mixed verdicts, newest first, at most 50", () => {
    const on = data<Autopilot>(get("/profiles/demo/autopilot"));
    expect(on.state).toBe("on");
    expect(on.next_cycle_at).not.toBeNull();
    expect(new Set(on.decisions.map((d) => d.verdict))).toEqual(new Set(["applied", "rejected", "skipped", "failed"]));
    const ats = on.decisions.map((d) => d.at);
    expect([...ats].sort().reverse()).toEqual(ats);
    expect(on.decisions.length).toBeLessThanOrEqual(50);
    const halted = data<Autopilot>(get("/profiles/hl-micro/autopilot"));
    expect(halted.state).toBe("halted");
    expect(halted.reason).toMatch(/daily loss/);
    expect(halted.next_cycle_at).toBeNull();
    expect(data<Autopilot>(get("/profiles/spot-live/autopilot")).state).toBe("off");
  });

  it("an older daemon answers 404; the error scenario 503", () => {
    expect(get("/profiles/hl-shadow/autopilot").status).toBe(404);
    expect(get("/profiles/demo/autopilot", `${COOKIE}; taos_mock_autopilot=na`).status).toBe(404);
    expect(get("/profiles/demo/autopilot", `${COOKIE}; taos_mock=error`).status).toBe(503);
  });

  it("autopilot-off: typed name required, no extra keys, on → off once", () => {
    expect(errorOf(off("demo", {})).code).toBe("confirm_mismatch");
    expect(errorOf(off("demo", { confirm: "x" })).code).toBe("confirm_mismatch");
    expect(errorOf(off("demo", { confirm: "demo", strategy: "momentum" })).code).toBe("bad_request");
    const r = off("demo");
    expect(data<{ result_code: string }>(r).result_code).toBe("turned_off");
    const after = data<Autopilot>(get("/profiles/demo/autopilot"));
    expect(after.state).toBe("off");
    expect(after.next_cycle_at).toBeNull();
    expect(errorOf(off("demo")).result_code).toBe("already_off");
  });

  it("there is no action to turn the autopilot on", () => {
    const r = handleMock({ method: "POST", url: "/api/v1/profiles/demo/actions/autopilot-on", cookie: COOKIE, body: JSON.stringify({ idempotency_key: key(), confirm: "demo" }), contentType: "application/json", headers: H });
    expect(r.status).toBe(404);
  });

  it("settings carry the autopilot group with the §1 keys and ranges", () => {
    const s = data<Settings>(get("/profiles/demo/settings"));
    const group = s.sections.find((x) => x.key === "autopilot");
    expect(group?.fields.map((f) => f.path)).toEqual([
      "autopilot.enabled",
      "autopilot.interval_minutes",
      "autopilot.max_active",
      "autopilot.max_actions_per_day",
      "autopilot.max_backtests_per_day",
      "autopilot.cooldown_hours",
      "autopilot.stop_on_daily_loss_pct",
      "autopilot.stop_on_drawdown_pct",
    ]);
    const enabled = group?.fields[0];
    expect(enabled).toMatchObject({ kind: "bool", direction: "true_loosens", value: true });
    expect(group?.fields.find((f) => f.path === "autopilot.interval_minutes")).toMatchObject({ min: "60", max: "1440" });
    const spot = data<Settings>(get("/profiles/spot-live/settings"));
    expect(spot.sections.find((x) => x.key === "autopilot")?.fields[0]?.value).toBe(false);
  });
});
