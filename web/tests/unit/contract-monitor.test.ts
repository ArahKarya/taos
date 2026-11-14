/**
 * Monitor Live contract: mock/fixtures/monitor are byte-identical copies of the backend fixtures in
 * tests/fixtures/ui_api/monitor, and the mock answers `GET activity` with the same shape, the same
 * cursor rules (only newer events, 400 bad_cursor) and no free text.
 */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { handleMock, type MockResponse } from "../../mock/handler";
import type { Activity } from "../../src/api/typesMonitor";
import { shapeDiff } from "./shape";

const DIR = join(__dirname, "../../mock/fixtures/monitor");
const BACKEND = join(__dirname, "../../../tests/fixtures/ui_api/monitor");
const fixture = (name: string) => JSON.parse(readFileSync(join(DIR, `${name}.json`), "utf8")) as unknown;
const COOKIE = "taos_auth=tailnet";
const get = (url: string, cookie = COOKIE): MockResponse => handleMock({ method: "GET", url: `/api/v1${url}`, cookie });
const data = (r: MockResponse) => (r.body as { data: Activity }).data;
const CODE = /^[A-Za-z0-9][A-Za-z0-9_.:/@+-]{0,79}$/;

describe("Monitor fixtures", () => {
  it("mock/fixtures/monitor are identical copies of tests/fixtures/ui_api/monitor", () => {
    const names = readdirSync(BACKEND).filter((f) => f.endsWith(".json")).sort();
    expect(readdirSync(DIR).filter((f) => f.endsWith(".json")).sort()).toEqual(names);
    for (const name of names) expect(readFileSync(join(DIR, name), "utf8"), name).toBe(readFileSync(join(BACKEND, name), "utf8"));
  });

  it("GET activity has the fixture's shape", () => {
    const res = get("/profiles/demo/activity");
    expect(res.status).toBe(200);
    expect(shapeDiff(fixture("activity"), res.body)).toEqual([]);
  });
});

describe("Monitor mock behaviour", () => {
  it("covers every kind, a running LLM-or-backtest card and a schedule; names and statuses are codes", () => {
    const d = data(get("/profiles/demo/activity"));
    expect(d.daemon).toEqual({ available: true, code: null });
    expect(d.events.length).toBeGreaterThan(20);
    expect(new Set(d.events.map((e) => e.kind))).toEqual(new Set(["llm", "data", "strategy", "risk", "order", "autopilot", "backtest", "scheduler", "research"]));
    expect(d.running.length).toBeGreaterThan(0);
    expect(d.schedule.length).toBeGreaterThan(0);
    const seqs = d.events.map((e) => e.seq);
    expect([...seqs].sort((a, b) => a - b)).toEqual(seqs);
    for (const e of [...d.events, ...d.running]) {
      expect(e.name).toMatch(CODE);
      if (e.status !== null) expect(e.status).toMatch(/^[A-Za-z][A-Za-z_]{0,31}$/);
      for (const v of Object.values(e.attrs)) if (typeof v === "string") expect(v).toMatch(CODE);
    }
  });

  it("the cursor returns only newer events; a bad cursor is 400", () => {
    const first = data(get("/profiles/demo/activity"));
    const again = data(get(`/profiles/demo/activity?cursor=${first.cursor ?? ""}`));
    const last = Math.max(...first.events.map((e) => e.seq));
    for (const e of again.events) expect(e.seq).toBeGreaterThan(last);
    expect(get("/profiles/demo/activity?cursor=nope").status).toBe(400);
  });

  it("a stopped daemon answers 200 with a reason code and the schedule only", () => {
    const d = data(get("/profiles/spot-live/activity"));
    expect(d.daemon).toEqual({ available: false, code: "daemon_down" });
    expect(d.events).toEqual([]);
    expect(d.schedule.length).toBeGreaterThan(0);
  });

  it("unknown profile 404, error scenario 503", () => {
    expect(get("/profiles/nope/activity").status).toBe(404);
    expect(get("/profiles/demo/activity", `${COOKIE}; taos_mock=error`).status).toBe(503);
  });
});

describe("Monitor mock is time-independent", () => {
  afterEach(() => vi.useRealTimers());

  it("always has something running, at every 5 s over 20 minutes (no idle gap for tests to land in)", () => {
    vi.useFakeTimers();
    const base = Date.UTC(2026, 10, 14, 9, 0, 0);
    for (let s = 0; s < 20 * 60; s += 5) {
      vi.setSystemTime(base + s * 1000);
      const d = data(get("/profiles/demo/activity"));
      expect(d.running.length, `t+${s}s`).toBeGreaterThan(0);
    }
  });
});
