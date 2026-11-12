/**
 * The mock must have the U4b contract's shape (fixtures from feat/u4-strategy copied to
 * mock/fixtures/u4/strategy) and refuse like the daemon (§1 edit rule, §3 refusals).
 */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { beforeEach, describe, expect, it } from "vitest";
import { handleMock, resetMock, type MockResponse } from "../../mock/handler";
import { cliEdit } from "../../mock/u4strategy";
import { shapeDiff } from "./shape";

const DIR = join(__dirname, "../../mock/fixtures/u4/strategy");
const fixture = (name: string) => JSON.parse(readFileSync(join(DIR, `${name}.json`), "utf8")) as unknown;
const COOKIE = "taos_auth=tailnet";
const H = { "x-taos-action": "1", "sec-fetch-site": "same-origin" };
let n = 0;
const key = () => `strat-key-${String((n += 1)).padStart(8, "0")}`;
const get = (url: string) => handleMock({ method: "GET", url: `/api/v1${url}`, cookie: COOKIE });
const data = <T,>(r: MockResponse) => (r.body as { data: T }).data;
const code = (r: MockResponse) => (r.body as { error: { code: string; result_code?: string } }).error;

function post(name: string, body: Record<string, unknown> = {}, profile = "demo"): MockResponse {
  return handleMock({ method: "POST", url: `/api/v1/profiles/${profile}/actions/${name}`, cookie: COOKIE, body: JSON.stringify({ idempotency_key: key(), ...body }), contentType: "application/json", headers: H });
}
function validate(body: Record<string, unknown>, cookie = COOKIE, headers: Record<string, string> = H): MockResponse {
  return handleMock({ method: "POST", url: "/api/v1/profiles/demo/strategies/validate", cookie, body: JSON.stringify(body), contentType: "application/json", headers });
}
const src = (name: string, profile = "demo") => data<{ sha256: string; content: string; status: string; edit_mode: string; staged: { version_id: number } | null }>(get(`/profiles/${profile}/strategies/${name}/source`));

beforeEach(() => resetMock());

function stagedSave(): MockResponse {
  const s = src("momentum");
  return post("strategy-save", { strategy: "momentum", content: s.content.replace("fast: 20", "fast: 10"), base_sha256: s.sha256 });
}

const FIXTURE_REQUESTS: Record<string, () => MockResponse> = {
  source: () => get("/profiles/demo/strategies/mean-revert/source"),
  versions: () => {
    stagedSave();
    return get("/profiles/demo/strategies/momentum/versions");
  },
  version: () => get(`/profiles/demo/strategies/momentum/versions/${data<{ id: number }[]>(get("/profiles/demo/strategies/momentum/versions"))[0]?.id ?? 0}`),
  diff: () => {
    const id = data<{ result: { version_id: number } }>(stagedSave()).result.version_id;
    return get(`/profiles/demo/strategies/momentum/diff?from=live&to=${id}`);
  },
  templates: () => get("/profiles/demo/strategy-templates"),
  validate_ok: () => validate({ content: src("mean-revert").content, name: "mean-revert" }),
  validate_errors: () => validate({ content: src("mean-revert").content.replace("fast: 10", "fast: 90").replace("max_order_pct: 2", "max_order_pct: 5") }),
  action_strategy_save: () => {
    const s = src("mean-revert");
    return post("strategy-save", { strategy: "mean-revert", content: `${s.content}\nCatatan baru.\n`, base_sha256: s.sha256 });
  },
  action_strategy_save_staged: stagedSave,
  action_strategy_create: () => post("strategy-create", { strategy: "my-trend", template: "ema-trend-4h" }),
  action_strategy_activate: () => post("strategy-activate", { strategy: "mean-revert", sha256: src("mean-revert").sha256, confirm: "demo" }),
  action_strategy_archive: () => post("strategy-archive", { strategy: "momentum", confirm: "demo" }),
  action_strategy_restore: () => {
    post("strategy-archive", { strategy: "momentum", confirm: "demo" });
    return post("strategy-restore", { strategy: "momentum", to: "draft", confirm: "demo" });
  },
  error_base_changed: () => post("strategy-save", { strategy: "mean-revert", content: src("mean-revert").content, base_sha256: "0".repeat(64) }),
  error_overrides_loosen: () => {
    // The web never saves a loosening override; a shell edit can put one in the file.
    cliEdit("demo", "mean-revert", src("mean-revert").content.replace("max_order_pct: 2", "max_order_pct: 5"));
    return post("strategy-activate", { strategy: "mean-revert", sha256: src("mean-revert").sha256, confirm: "demo" });
  },
  audit_strategy_version: () => {
    stagedSave();
    return get("/profiles/demo/audit?kind=strategy_version");
  },
};

const STATUS: Record<string, number> = { error_base_changed: 409, error_overrides_loosen: 409 };

describe("mock API matches the U4b contract fixtures", () => {
  it("has a request for every U4b fixture", () => {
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

describe("U4b rules in the mock", () => {
  it("edit rule: draft = file, active = staged (file untouched), archived = refused", () => {
    expect(src("mean-revert").edit_mode).toBe("file");
    const before = src("momentum");
    expect(before.edit_mode).toBe("staged");
    const r = data<{ result_code: string; result: { mode: string; version_id: number; live_sha256: string } }>(stagedSave());
    expect(r.result_code).toBe("staged");
    expect(r.result.live_sha256).toBe(before.sha256);
    expect(src("momentum").sha256).toBe(before.sha256);
    expect(src("momentum").staged?.version_id).toBe(r.result.version_id);
    post("strategy-archive", { strategy: "momentum", confirm: "demo" });
    const after = src("momentum");
    expect(after.edit_mode).toBe("refused");
    expect(code(post("strategy-save", { strategy: "momentum", content: after.content, base_sha256: after.sha256 })).result_code).toBe("archived");
  });

  it("refuses status/created_by changes, invalid text and loosening overrides at activation", () => {
    const s = src("mean-revert");
    const save = (content: string) => code(post("strategy-save", { strategy: "mean-revert", content, base_sha256: s.sha256 })).result_code;
    expect(save(s.content.replace("status: draft", "status: active"))).toBe("status_changed");
    expect(save(s.content.replace("created_by: operator", "created_by: agent"))).toBe("created_by_changed");
    expect(save(s.content.replace("fast: 10", "fast: 80"))).toBe("invalid_strategy");
    const staged = data<{ result: { version_id: number; sha256: string } }>(stagedSave()).result;
    expect(code(post("strategy-activate", { strategy: "momentum", sha256: "f".repeat(64), version_id: staged.version_id, confirm: "demo" })).result_code).toBe("sha_mismatch");
    expect(data<{ result_code: string }>(post("strategy-activate", { strategy: "momentum", sha256: staged.sha256, version_id: staged.version_id, confirm: "demo" })).result_code).toBe("activated");
    expect(src("momentum").staged).toBeNull();
  });

  it("restore never goes to active; create refuses existing names and unknown templates", () => {
    post("strategy-archive", { strategy: "momentum", confirm: "demo" });
    expect(post("strategy-restore", { strategy: "momentum", to: "active", confirm: "demo" }).status).toBe(400);
    expect(code(post("strategy-restore", { strategy: "mean-revert", to: "draft", confirm: "demo" })).result_code).toBe("not_archived");
    expect(code(post("strategy-create", { strategy: "momentum", template: "ema-trend-4h" })).result_code).toBe("exists");
    expect(code(post("strategy-create", { strategy: "baru-1", template: "nope" })).result_code).toBe("unknown_template");
    expect(post("strategy-create", { strategy: "Bad_Name", template: "ema-trend-4h" }).status).toBe(400);
    post("strategy-create", { strategy: "baru-1", template: "ema-trend-4h" });
    const list = data<{ name: string; status: string }[]>(get("/profiles/demo/strategies"));
    expect(list.find((x) => x.name === "baru-1")?.status).toBe("draft");
  });

  it("validate: line-numbered errors, CSRF rules, token mode", () => {
    const s = src("mean-revert");
    const bad = data<{ valid: boolean; errors: { code: string; line: number }[] }>(validate({ content: s.content.replace("fast: 10", "fast: 90"), name: "mean-revert" }));
    expect(bad.valid).toBe(false);
    expect(bad.errors[0]).toMatchObject({ code: "schema", line: 14 });
    expect(data<{ errors: { code: string }[] }>(validate({ content: "no frontmatter" })).errors[0]?.code).toBe("frontmatter");
    expect(data<{ errors: { code: string }[] }>(validate({ content: s.content, name: "other" })).errors[0]?.code).toBe("name");
    expect(validate({ content: "x" }, COOKIE, {}).status).toBe(403);
    expect(code(validate({ content: "x" }, "taos_auth=token")).code).toMatch(/token_mode|unauthorized/);
  });

  it("U3 unpause refuses after a U4 write since the web pause", () => {
    post("strategy-pause", { strategy: "momentum" });
    stagedSave();
    expect(code(post("strategy-unpause", { strategy: "momentum", confirm: "demo" })).result_code).toBe("not_paused");
  });

  it("backtest accepts a known version_id and refuses an unknown one", () => {
    const bt = (version_id: number) => post("backtest", { strategy: "momentum", mode: "run", from: "2026-08-01", to: "2026-11-01", version_id });
    expect(code(bt(9999)).result_code).toBe("unknown_version");
    const id = data<{ id: number }[]>(get("/profiles/demo/strategies/momentum/versions"))[0]?.id ?? 0;
    expect(bt(id).status).toBe(200);
  });
});
