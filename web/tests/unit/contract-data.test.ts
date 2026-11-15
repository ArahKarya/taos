/** Data Hub contract: mock/fixtures/data is an identical copy of the backend fixture and the mock matches it. */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { handleMock, type MockResponse } from "../../mock/handler";
import type { DataCoverage } from "../../src/api/typesData";
import { shapeDiff } from "./shape";

const FILE = "data/coverage.json";
const MOCK = join(__dirname, "../../mock/fixtures", FILE);
const BACKEND = join(__dirname, "../../../tests/fixtures/ui_api", FILE);
const get = (scenario = "normal"): MockResponse =>
  handleMock({ method: "GET", url: "/api/v1/profiles/demo/data/coverage", cookie: `taos_auth=tailnet; taos_mock=${scenario}` });
const data = (r: MockResponse) => (r.body as { data: DataCoverage }).data;

describe("data coverage contract", () => {
  it("fixture copy is byte-identical to the backend fixture", () => {
    expect(readFileSync(MOCK, "utf8")).toBe(readFileSync(BACKEND, "utf8"));
  });

  it("mock has the fixture's shape", () => {
    const res = get();
    expect(res.status).toBe(200);
    expect(shapeDiff(JSON.parse(readFileSync(MOCK, "utf8")) as unknown, res.body)).toEqual([]);
  });

  it("totals are computed from the series; empty scenario has no series", () => {
    const d = data(get());
    expect(d.totals.series).toBe(d.series.length);
    expect(d.totals.candles).toBe(d.series.reduce((n, s) => n + s.candles, 0));
    const e = data(get("empty"));
    expect(e.series).toEqual([]);
    expect(e.totals).toEqual({ series: 0, candles: 0, missing: 0, bytes: 0 });
  });
});
