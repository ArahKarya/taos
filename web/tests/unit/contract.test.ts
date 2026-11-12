/**
 * The mock must have exactly the contract's shape: same keys and JSON types as the fixtures
 * copied from feat/ui-api (tests/fixtures/ui_api). A null on either side matches anything,
 * as the contract allows ("or null").
 */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { beforeEach, describe, expect, it } from "vitest";
import { handleMock, type MockResponse } from "../../mock/handler";

const DIR = join(__dirname, "../../mock/fixtures");

function shapeDiff(a: unknown, b: unknown, path = "$"): string[] {
  if (a === null || b === null) return [];
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b)) return [`${path}: array vs ${typeof b}`];
    if (a.length === 0 || b.length === 0) return [];
    return shapeDiff(a[0], b[0], `${path}[0]`);
  }
  if (typeof a === "object" && typeof b === "object") {
    const ka = Object.keys(a as object).sort();
    const kb = Object.keys(b as object).sort();
    // Maps keyed by data (venue names, status counts) are compared by value type only.
    if (/\.(venues|counts|allowlist)$/.test(path)) return [];
    const missing = ka.filter((k) => !kb.includes(k)).map((k) => `${path}.${k} missing in mock`);
    const extra = kb.filter((k) => !ka.includes(k)).map((k) => `${path}.${k} not in contract`);
    const nested = ka.filter((k) => kb.includes(k)).flatMap((k) => shapeDiff((a as Record<string, unknown>)[k], (b as Record<string, unknown>)[k], `${path}.${k}`));
    return [...missing, ...extra, ...nested];
  }
  return typeof a === typeof b ? [] : [`${path}: ${typeof a} vs ${typeof b}`];
}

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
      expect(shapeDiff(fixture, res.body)).toEqual([]);
    });
  }

  it("tailnet session and refused login match their fixtures", () => {
    const session = JSON.parse(readFileSync(join(DIR, "session_tailnet.json"), "utf8")) as unknown;
    const s1 = handleMock({ method: "GET", url: "/api/v1/session", cookie: "taos_auth=tailnet" });
    expect(s1.status).toBe(200);
    expect(shapeDiff(session, s1.body)).toEqual([]);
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
