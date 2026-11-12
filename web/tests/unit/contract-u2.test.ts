/**
 * The mock must have the U2 contract's shape: same keys and JSON types as the fixtures copied
 * from tests/fixtures/ui_api/u2 (feat/u2-api) into mock/fixtures/u2, including the `meta` extras.
 */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { handleMock, logStreamTick } from "../../mock/handler";
import { shapeDiff } from "./shape";

const DIR = join(__dirname, "../../mock/fixtures/u2");
const fixture = (name: string) => JSON.parse(readFileSync(join(DIR, `${name}.json`), "utf8")) as unknown;
const get = (url: string) => handleMock({ method: "GET", url, cookie: "taos_auth=tailnet" });

const ROUTES: Record<string, string> = {
  logs: "/api/v1/profiles/demo/logs",
  audit: "/api/v1/profiles/demo/audit",
  strategy_detail: "/api/v1/profiles/demo/strategies/momentum",
  strategy_errors: "/api/v1/profiles/demo/strategy-errors",
  events: "/api/v1/profiles/demo/events",
  research: "/api/v1/profiles/demo/research",
  pipeline_run: "/api/v1/profiles/demo/pipeline/runs/r-202",
  agent_sessions: "/api/v1/profiles/demo/agent/sessions",
  agent_memory: "/api/v1/profiles/demo/agent/memory",
};

describe("mock API matches the U2 contract fixtures", () => {
  it("has a route for every U2 fixture", () => {
    const names = readdirSync(DIR).filter((f) => f.endsWith(".json")).map((f) => f.replace(/\.json$/, ""));
    expect(names.sort()).toEqual(Object.keys(ROUTES).sort());
  });

  for (const [name, url] of Object.entries(ROUTES)) {
    it(`${name} has the fixture's shape`, () => {
      const res = get(url);
      expect(res.status).toBe(200);
      expect(shapeDiff(fixture(name), res.body)).toEqual([]);
    });
  }

  it("the stream's log event has the shape of stream_logs.txt", () => {
    const raw = readFileSync(join(DIR, "stream_logs.txt"), "utf8");
    const line = raw.split("\n").find((l) => l.startsWith("data: ") && l.includes('"lines":[{'));
    const sample = JSON.parse((line ?? "").slice(6)) as unknown;
    const tick = logStreamTick("demo", {});
    const ev = { ...tick(), lines: (get("/api/v1/profiles/demo/logs?limit=1").body as { data: unknown[] }).data };
    expect(shapeDiff(sample, ev)).toEqual([]);
  });

  it("validates like the server and keeps decimals as strings", () => {
    expect(get("/api/v1/profiles/demo/logs?level=loud").status).toBe(400);
    expect(get("/api/v1/profiles/demo/logs?limit=500").status).toBe(400);
    expect(get("/api/v1/profiles/demo/audit?kind=nope").status).toBe(400);
    expect(get("/api/v1/profiles/demo/strategies/ghost").status).toBe(404);
    expect(get("/api/v1/profiles/demo/pipeline/runs/ghost").status).toBe(404);
    const ev = (get("/api/v1/profiles/demo/events").body as { data: { confidence: unknown; cost_usd: unknown }[] }).data[0];
    expect(typeof ev?.confidence).toBe("string");
    expect(typeof ev?.cost_usd).toBe("string");
  });

  it("logs page newest first and the cursor continues below", () => {
    const first = get("/api/v1/profiles/demo/logs?limit=5").body as { data: { id: string; ts: string }[]; meta: { next_cursor: string } };
    expect(first.data).toHaveLength(5);
    expect(first.data[0]?.ts.localeCompare(first.data[4]?.ts ?? "")).toBeGreaterThan(0);
    const next = get(`/api/v1/profiles/demo/logs?limit=5&cursor=${encodeURIComponent(first.meta.next_cursor)}`).body as { data: { id: string }[] };
    expect(next.data.map((l) => l.id)).not.toContain(first.data[4]?.id);
  });
});
