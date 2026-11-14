/**
 * Review contract: mock/fixtures/review are byte-identical copies of the backend fixtures in
 * tests/fixtures/ui_api/review, and the mock answers `GET trade-review` / `GET regime` with the
 * same shape, a clean empty state, and no free text.
 */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { handleMock, type MockResponse } from "../../mock/handler";
import type { Regime, TradeReview } from "../../src/api/typesReview";
import { shapeDiff } from "./shape";

const DIR = join(__dirname, "../../mock/fixtures/review");
const BACKEND = join(__dirname, "../../../tests/fixtures/ui_api/review");
const fixture = (name: string) => JSON.parse(readFileSync(join(DIR, `${name}.json`), "utf8")) as unknown;
const get = (url: string, scenario = "normal"): MockResponse =>
  handleMock({ method: "GET", url: `/api/v1${url}`, cookie: `taos_auth=tailnet; taos_mock=${scenario}` });
const data = <T>(r: MockResponse) => (r.body as { data: T }).data;
const CODE = /^[A-Za-z0-9][A-Za-z0-9 _.:/%>=,+-]{0,239}$/;

describe("review fixtures", () => {
  it("mock/fixtures/review are identical copies of tests/fixtures/ui_api/review", () => {
    const names = readdirSync(BACKEND).filter((f) => f.endsWith(".json")).sort();
    expect(readdirSync(DIR).filter((f) => f.endsWith(".json")).sort()).toEqual(names);
    for (const name of names) expect(readFileSync(join(DIR, name), "utf8"), name).toBe(readFileSync(join(BACKEND, name), "utf8"));
  });

  it("GET trade-review has the fixture's shape", () => {
    const res = get("/profiles/demo/trade-review");
    expect(res.status).toBe(200);
    expect(shapeDiff(fixture("trade_review"), res.body)).toEqual([]);
  });

  it("GET regime has the fixture's shape", () => {
    const res = get("/profiles/demo/regime?timeframe=1h");
    expect(res.status).toBe(200);
    expect(shapeDiff(fixture("regime"), res.body)).toEqual([]);
  });
});

describe("review mock behaviour", () => {
  it("trade review is consistent: counts, streaks, sorted newest first, codes only", () => {
    const d = data<TradeReview>(get("/profiles/demo/trade-review"));
    expect(d.count).toBe(d.trades.length);
    expect(d.summary.wins + d.summary.losses).toBeLessThanOrEqual(d.count);
    expect(d.by_strategy.reduce((n, s) => n + s.count, 0)).toBe(d.count);
    const times = d.trades.map((t) => t.closed_at);
    expect([...times].sort().reverse()).toEqual(times);
    for (const t of d.trades) {
      expect(t.exit_reason).toMatch(/^[a-z_]+$/);
      expect(typeof t.pnl).toBe("string");
    }
    expect(d.trades.some((t) => t.r_multiple === null)).toBe(true);
    expect(d.trades.some((t) => t.r_multiple !== null)).toBe(true);
  });

  it("empty scenario is the empty state: zero trades, null aggregates", () => {
    const d = data<TradeReview>(get("/profiles/demo/trade-review", "empty"));
    expect(d.count).toBe(0);
    expect(d.trades).toEqual([]);
    expect(d.by_strategy).toEqual([]);
    expect(d.summary.win_rate_pct).toBeNull();
    expect(d.summary.worst).toBeNull();
  });

  it("regime lists the profile's symbols; spot says it cannot short, perp can", () => {
    const spot = data<Regime>(get("/profiles/demo/regime"));
    expect(spot.short_capable).toBe(false);
    expect(spot.symbols.map((s) => s.symbol)).toContain("BTC/USDT");
    for (const row of spot.symbols) {
      expect(row.allowed.every((a) => a === "long" || a === "short")).toBe(true);
      if (row.rationale) expect(row.rationale).toMatch(CODE);
    }
    expect(data<Regime>(get("/profiles/hl-micro/regime")).short_capable).toBe(true);
  });

  it("regime honours the timeframe and rejects unknown ones with 400", () => {
    expect(data<Regime>(get("/profiles/demo/regime?timeframe=4h")).timeframe).toBe("4h");
    const bad = get("/profiles/demo/regime?timeframe=7m");
    expect(bad.status).toBe(400);
    expect((bad.body as { error: { code: string } }).error.code).toBe("bad_request");
  });

  it("regime empty scenario: no symbols", () => {
    expect(data<Regime>(get("/profiles/demo/regime", "empty")).symbols).toEqual([]);
  });

  it("limit is validated like the server (1..200)", () => {
    expect(get("/profiles/demo/trade-review?limit=0").status).toBe(400);
    expect(get("/profiles/demo/trade-review?limit=3").status).toBe(200);
    expect(data<TradeReview>(get("/profiles/demo/trade-review?limit=3")).trades.length).toBeLessThanOrEqual(3);
  });
});
