/**
 * The mock must have exactly the contract's shape: same keys and JSON types as the fixtures
 * copied from feat/ui-api (tests/fixtures/ui_api). A null on either side matches anything,
 * as the contract allows ("or null").
 */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { beforeEach, describe, expect, it } from "vitest";
import { handleMock, type MockResponse } from "../../mock/handler";
import { shapeDiff } from "./shape";

const DIR = join(__dirname, "../../mock/fixtures");

/** Token-mode session cookie (the shared fixtures describe token mode). */
function login(): string {
  const res = handleMock({ method: "POST", url: "/api/v1/login", cookie: "taos_auth=token", body: JSON.stringify({ token: "demo-token-not-a-secret" }), contentType: "application/json" });
  return `taos_auth=token; ${(res.headers["Set-Cookie"] ?? "").split(";")[0] ?? ""}`;
}

const ROUTES: Record<string, string> = {
  session: "/api/v1/session",
  profiles: "/api/v1/profiles",
  overview: "/api/v1/profiles/demo/overview",
  equity: "/api/v1/profiles/demo/equity",
  positions: "/api/v1/profiles/hl-micro/positions",
  orders: "/api/v1/profiles/demo/orders",
  trades: "/api/v1/profiles/demo/trades",
  fills: "/api/v1/profiles/demo/fills",
  decisions: "/api/v1/profiles/demo/decisions",
  strategies: "/api/v1/profiles/demo/strategies",
  signals: "/api/v1/profiles/demo/signals",
  jobs: "/api/v1/profiles/demo/jobs",
  pipeline: "/api/v1/profiles/demo/pipeline",
  llm_costs: "/api/v1/profiles/demo/llm-costs",
  risk: "/api/v1/profiles/demo/risk",
  kill_switch: "/api/v1/profiles/hl-micro/kill-switch",
  candles: "/api/v1/profiles/demo/candles?symbol=BTC/USDT&timeframe=1h",
};

/** U3 session keys are checked against the U3 fixtures (contract-u3.test.ts). */
const notU3 = (diff: string[]) => diff.filter((d) => !/^\$\.data\.(identity|can_act|can_act_code)\b/.test(d));

describe("mock API matches the U1 contract fixtures", () => {
  let cookie = "";
  beforeEach(() => {
    cookie = login();
  });
  const fixtures = readdirSync(DIR).filter((f) => f.endsWith(".json"));

  it("has a fixture for every routed endpoint", () => {
    for (const name of Object.keys(ROUTES)) expect(fixtures).toContain(`${name}.json`);
  });

  for (const [name, url] of Object.entries(ROUTES)) {
    it(`${name} has the fixture's shape`, () => {
      const fixture = JSON.parse(readFileSync(join(DIR, `${name}.json`), "utf8")) as unknown;
      const res: MockResponse = handleMock({ method: "GET", url, cookie });
      expect(res.status).toBe(200);
      expect(notU3(shapeDiff(fixture, res.body))).toEqual([]);
    });
  }

  it("tailnet session and refused login match their fixtures", () => {
    const session = JSON.parse(readFileSync(join(DIR, "session_tailnet.json"), "utf8")) as unknown;
    const s1 = handleMock({ method: "GET", url: "/api/v1/session", cookie: "taos_auth=tailnet" });
    expect(s1.status).toBe(200);
    expect(notU3(shapeDiff(session, s1.body))).toEqual([]);
    const refused = JSON.parse(readFileSync(join(DIR, "login_tailnet.json"), "utf8")) as unknown;
    const l = handleMock({ method: "POST", url: "/api/v1/login", cookie: "taos_auth=tailnet", body: "{}", contentType: "application/json" });
    expect(l.status).toBe(409);
    expect(l.body).toEqual(refused);
  });

  it("errors use the error envelope", () => {
    const fixture = JSON.parse(readFileSync(join(DIR, "error.json"), "utf8")) as unknown;
    const res = handleMock({ method: "GET", url: "/api/v1/profiles/nope/overview", cookie });
    expect(res.status).toBe(404);
    expect(shapeDiff(fixture, res.body)).toEqual([]);
  });

  it("decimals are strings, never JSON numbers", () => {
    const res = handleMock({ method: "GET", url: "/api/v1/profiles/demo/overview", cookie });
    const ov = (res.body as { data: { equity: Record<string, unknown> } }).data.equity;
    for (const key of ["value", "pnl_today", "drawdown_pct", "day_start"]) expect(typeof ov[key]).toBe("string");
  });
});
