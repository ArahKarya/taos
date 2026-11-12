import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { ApiError } from "../../src/api/client";
import { PROMOTION_RETRIES, promotionRetry, promotionRetryDelay } from "../../src/api/queriesU5";
import type { CheckItem, Promotion } from "../../src/api/typesU5";
import { errorText, outcomeText } from "../../src/i18n/u3";
import { checkLabel, reasonText, u5 } from "../../src/i18n/u5";
import { blockers, canCommit, checkTag, durationText, isLiveMode, profileNameOk, stagePhase } from "../../src/lib/promotion";
import { clockText, deadlineOf, secondsLeft } from "../../src/lib/remaining";

const fx = (name: string) => (JSON.parse(readFileSync(join(__dirname, "../../mock/fixtures/u5", `${name}.json`), "utf8")) as { data: unknown }).data;

const item = (id: string, status: string): CheckItem => ({ id, label: id, source: "web", status, value: null, threshold: null, detail: "" });

describe("promotion GET under the per-peer limit", () => {
  it("429 and 503 busy back off (Retry-After first), other errors keep the usual rule", () => {
    const limited = new ApiError(429, "rate_limited", "x", 7);
    expect(promotionRetry(0, limited)).toBe(true);
    expect(promotionRetry(PROMOTION_RETRIES, limited)).toBe(false);
    expect(promotionRetryDelay(0, limited)).toBe(7000);
    expect(promotionRetryDelay(2, new ApiError(503, "busy", "x"))).toBe(8000);
    expect(promotionRetryDelay(9, new ApiError(503, "busy", "x"))).toBe(60_000);
    expect(promotionRetry(0, new ApiError(503, "unavailable", "x"))).toBe(false);
    expect(promotionRetry(0, new ApiError(404, "not_found", "x"))).toBe(false);
  });
});

describe("checklist tags", () => {
  it("pass/fail/unknown map to [ OK ]/[FAIL]/[ ?? ]; anything else fails closed as ??", () => {
    expect(checkTag("pass")).toEqual({ kind: "ok", label: " OK " });
    expect(checkTag("fail")).toEqual({ kind: "fail", label: "FAIL" });
    expect(checkTag("unknown")).toEqual({ kind: "warn", label: " ?? " });
    expect(checkTag("weird").label).toBe(" ?? ");
  });

  it("blockers: blocked_by plus every item not passing (unknown blocks), no duplicates", () => {
    const list = [item("a", "pass"), item("b", "fail"), item("c", "unknown")];
    expect(blockers(list, ["b"])).toEqual(["b", "c"]);
    expect(blockers([item("a", "pass")], [])).toEqual([]);
  });
});

describe("stage phase and countdown", () => {
  it("follows the server state until the countdown runs out, then moves on", () => {
    expect(stagePhase({ state: "cooling_off" }, 30)).toBe("cooling_off");
    expect(stagePhase({ state: "cooling_off" }, 0)).toBe("ready");
    expect(stagePhase({ state: "ready" }, 10)).toBe("ready");
    expect(stagePhase({ state: "ready" }, 0)).toBe("expired");
    expect(stagePhase({ state: "expired" }, 100)).toBe("expired");
    expect(stagePhase({ state: "something" }, 100)).toBe("expired");
    expect(stagePhase({ state: "cooling_off" }, null)).toBe("cooling_off");
  });

  it("commit only in the window", () => {
    expect(canCommit("ready")).toBe(true);
    expect(canCommit("cooling_off")).toBe(false);
    expect(canCommit("expired")).toBe(false);
  });

  it("anchors remaining_s to when the answer arrived, never to an ISO time", () => {
    const received = 1_000_000;
    const deadline = deadlineOf(300, received);
    expect(secondsLeft(deadline, received)).toBe(300);
    expect(secondsLeft(deadline, received + 299_500)).toBe(1);
    expect(secondsLeft(deadline, received + 400_000)).toBe(0);
    expect(clockText(300)).toBe("05:00");
    expect(clockText(3661)).toBe("1:01:01");
    expect(durationText(900)).toBe("15 menit");
    expect(durationText(45)).toBe("45 detik");
  });
});

describe("inputs and modes", () => {
  it("paper/script names follow the CLI rule; empty means not given", () => {
    expect(profileNameOk("")).toBe(true);
    expect(profileNameOk("demo-paper_1")).toBe(true);
    expect(profileNameOk("Demo")).toBe(false);
    expect(profileNameOk("-x")).toBe(false);
    expect(profileNameOk("a".repeat(65))).toBe(false);
  });

  it("live and live_micro are loud", () => {
    expect(isLiveMode("live")).toBe(true);
    expect(isLiveMode("live_micro")).toBe(true);
    expect(isLiveMode("shadow")).toBe(false);
    expect(isLiveMode(null)).toBe(false);
  });
});

describe("U5 translations", () => {
  it("every checklist id of the spec has an Indonesian label; doctor items and unknown ids fall back", () => {
    for (const id of ["days_running", "closed_trades", "days_in_shadow", "clean_reconciliation", "compared_with_paper", "behaves_like_paper", "shadow_history", "kill_switch_off", "reconciliation_healthy", "no_pending_tx_fees", "privilege_separation", "no_restart_pending", "target_config_valid", "config_readable"]) {
      expect(checkLabel(id, "EN")).not.toBe("EN");
    }
    expect(checkLabel("doctor:secrets", "doctor secrets")).toBe("doctor: secrets");
    expect(checkLabel("brand_new", "Brand new")).toBe("Brand new");
    expect(checkLabel("brand_new", "")).toBe("brand_new");
  });

  it("every not-evaluated reason is translated; unknown reasons show the code", () => {
    for (const r of ["daemon_down", "daemon_no_ui_socket", "daemon_actions_off", "daemon_too_old", "evaluation_failed"]) expect(reasonText(r)).toBe(u5.reason[r]);
    expect(reasonText("x_new")).toContain("x_new");
  });

  it("every U5 result and refusal code is translated; unknown codes fall back with the code", () => {
    for (const [a, c] of [["promote", "staged"], ["promote-commit", "applied"], ["promote-cancel", "cancelled"], ["demote", "demoted"]] as const) {
      expect(outcomeText(a, c)).not.toContain(c);
    }
    const refusals = ["target_mismatch", "no_promotion", "new_profile_required", "kill_switch_active", "reconciliation_unhealthy", "tx_fees_pending", "privsep_missing", "restart_pending", "not_ready", "already_staged", "cool_off", "stage_expired", "stage_not_found", "stage_not_pending", "not_demotable", "positions_open"];
    for (const c of refusals) expect(errorText("refused", c)).not.toContain(c);
    expect(errorText("refused", "brand_new_code")).toContain("brand_new_code");
    expect(errorText("confirm_mismatch")).not.toContain("confirm_mismatch");
  });

  it("the fixtures' checklist ids and history events are all translated", () => {
    const p = fx("promotion") as Promotion;
    for (const c of p.checklist) expect(checkLabel(c.id, "")).not.toBe(c.id);
    for (const e of ["staged", "cancelled", "applied", "demoted", "refused", "failed"]) expect(u5.history.events[e]).toBeTruthy();
    expect(u5.stage.states[p.stage?.state ?? ""]).toBeTruthy();
  });
});
