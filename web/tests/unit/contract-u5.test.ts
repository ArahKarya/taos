/**
 * The mock must have the U5 contract's shape: same keys and JSON types as the fixtures copied
 * from tests/fixtures/ui_api/u5 (feat/u5-promote) into mock/fixtures/u5, for every read, action
 * and refusal; and it must refuse like the server (gates, cool-off, no override keys).
 */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { beforeEach, describe, expect, it } from "vitest";
import { handleMock, resetMock, type MockResponse } from "../../mock/handler";
import { shapeDiff } from "./shape";

const DIR = join(__dirname, "../../mock/fixtures/u5");
const fixture = (name: string) => JSON.parse(readFileSync(join(DIR, `${name}.json`), "utf8")) as unknown;
const COOKIE = "taos_auth=tailnet";
const FAST = `${COOKIE}; taos_mock_cooloff=0`;
const H = { "x-taos-action": "1", "sec-fetch-site": "same-origin" };
const P = "hl-shadow";
let n = 0;
const key = () => `u5-test-key-${String((n += 1)).padStart(8, "0")}`;

const get = (url: string) => handleMock({ method: "GET", url: `/api/v1${url}`, cookie: COOKIE });
function post(name: string, body: Record<string, unknown> = {}, opts: { cookie?: string; profile?: string } = {}): MockResponse {
  return handleMock({
    method: "POST",
    url: `/api/v1/profiles/${opts.profile ?? P}/actions/${name}`,
    cookie: opts.cookie ?? COOKIE,
    body: JSON.stringify({ idempotency_key: key(), ...body }),
    contentType: "application/json",
    headers: H,
  });
}
const data = <T,>(r: MockResponse) => (r.body as { data: T }).data;
const errorOf = (r: MockResponse) => (r.body as { error: { code: string; result_code?: string; message: string } }).error;

const promote = (cookie = COOKIE) => post("promote", { confirm: P, target: "live_micro", confirm_mode: "live_micro", paper_profile: "demo" }, { cookie });
const stageId = (r: MockResponse) => data<{ result: { stage_id: string } }>(r).result.stage_id;
const commit = (id: string) => post("promote-commit", { confirm: P, confirm_mode: "live_micro", stage_id: id });

beforeEach(() => resetMock());

const FIXTURE_REQUESTS: Record<string, () => MockResponse> = {
  promotion: () => {
    promote();
    return get(`/profiles/${P}/promotion?paper=demo&script=demo&baselines=true`);
  },
  promotion_unavailable: () => get("/profiles/spot-live/promotion"),
  promotion_history: () => {
    promote();
    return get(`/profiles/${P}/promotion/history`);
  },
  audit_promotion: () => {
    promote();
    return get(`/profiles/${P}/audit?kind=promotion`);
  },
  action_promote: () => promote(),
  action_promote_cancel: () => post("promote-cancel", { stage_id: stageId(promote()) }),
  action_promote_commit: () => commit(stageId(promote(FAST))),
  action_demote: () => {
    commit(stageId(promote(FAST)));
    return post("demote", { confirm: P, target: "shadow" });
  },
  error_cool_off: () => commit(stageId(promote())),
  error_not_ready: () => post("promote", { confirm: P, target: "live_micro", confirm_mode: "live_micro" }),
};

const STATUS: Record<string, number> = { error_cool_off: 409, error_not_ready: 409 };

describe("mock API matches the U5 contract fixtures", () => {
  it("has a request for every U5 fixture", () => {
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

  it("refusal codes: not_ready lists items, cool_off, double typed confirm, no override keys", () => {
    expect(errorOf(FIXTURE_REQUESTS.error_not_ready?.() as MockResponse)).toMatchObject({ code: "refused", result_code: "not_ready", message: expect.stringContaining("compared_with_paper") as unknown });
    expect(errorOf(post("promote", { confirm: P, target: "live_micro", confirm_mode: "live" })).code).toBe("confirm_mismatch");
    expect(errorOf(post("promote", { confirm: "x", target: "live_micro", confirm_mode: "live_micro" })).code).toBe("confirm_mismatch");
    expect(errorOf(post("promote", { confirm: P, target: "live_micro", confirm_mode: "live_micro", override: true })).code).toBe("bad_request");
    expect(errorOf(post("promote", { confirm: P, target: "live", confirm_mode: "live", paper_profile: "demo" })).result_code).toBe("target_mismatch");
  });

  it("paper needs a new profile; live_micro has no next step; demote refused with open positions", () => {
    expect(errorOf(post("promote", { confirm: "demo", target: "shadow", confirm_mode: "shadow" }, { profile: "demo" })).result_code).toBe("new_profile_required");
    expect(errorOf(post("promote", { confirm: "hl-micro", target: "live", confirm_mode: "live" }, { profile: "hl-micro" })).result_code).toBe("no_promotion");
    expect(errorOf(post("demote", { confirm: "hl-micro", target: "shadow" }, { profile: "hl-micro" })).result_code).toBe("positions_open");
    expect(errorOf(post("demote", { confirm: "hl-micro", target: "paper" }, { profile: "hl-micro" })).result_code).toBe("not_demotable");
  });

  it("stage flow: already_staged, commit keeps the stage open on refusal, commit writes, restart pending blocks", () => {
    const id = stageId(promote());
    expect(errorOf(promote()).result_code).toBe("already_staged");
    expect(errorOf(commit(id)).result_code).toBe("cool_off");
    expect(data<{ stage: { id: string; state: string } }>(get(`/profiles/${P}/promotion?paper=demo`)).stage).toMatchObject({ id, state: "cooling_off" });
    expect(errorOf(post("promote-commit", { confirm: P, confirm_mode: "live", stage_id: id })).code).toBe("confirm_mismatch");
    expect(data<{ result_code: string }>(post("promote-cancel", { stage_id: id })).result_code).toBe("cancelled");
    expect(errorOf(post("promote-cancel", { stage_id: id })).result_code).toBe("stage_not_pending");

    const id2 = stageId(promote(FAST));
    expect(data<{ result_code: string }>(commit(id2)).result_code).toBe("applied");
    const after = data<{ current_mode: string; running_mode: string; restart_required: boolean }>(get(`/profiles/${P}/promotion`));
    expect(after).toMatchObject({ current_mode: "live_micro", running_mode: "shadow", restart_required: true });
    const events = data<{ event: string }[]>(get(`/profiles/${P}/promotion/history`)).map((e) => e.event);
    expect(events).toEqual(expect.arrayContaining(["staged", "refused", "cancelled", "applied"]));
  });

  it("validates the paper/script names of the read", () => {
    expect(get(`/profiles/${P}/promotion?paper=Bad Name`).status).toBe(400);
    expect(get(`/profiles/${P}/promotion?baselines=yes`).status).toBe(400);
  });
});
