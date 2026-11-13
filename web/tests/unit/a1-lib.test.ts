/** A1 autopilot pure helpers + text: chips, verdicts, quota, params, enabling detection, codes. */
import { describe, expect, it } from "vitest";
import { a1, actionWord, quotaText, runNowBlock, stateWord, verdictWord } from "../../src/i18n/a1";
import { fieldLabel, sectionTitle, unitText } from "../../src/i18n/u4settings";
import { errorText, outcomeText } from "../../src/i18n/u3";
import { ACTION_POLICY } from "../../src/lib/confirm";
import { classify } from "../../src/lib/settings";
import { canTurnOff, enablesAutopilot, hasDetail, isSystemRow, paramLines, quotaPct, reasonText, stateChip, verdictTag } from "../../src/lib/autopilot";

describe("state chip", () => {
  it("OFF muted, ON amber, HALTED red; unknown is loud, never shown as off", () => {
    expect(stateChip("off")).toEqual({ cls: "tag tag-off", tone: "muted" });
    expect(stateChip("on")).toEqual({ cls: "tag tag-warn", tone: "amber" });
    expect(stateChip("halted")).toEqual({ cls: "tag tag-danger", tone: "danger" });
    expect(stateChip("paused").tone).toBe("unknown");
    expect(stateChip("paused").cls).toContain("tag-warn");
    expect(stateWord("halted")).toBe("HALTED");
    expect(stateWord("weird")).toBe("WEIRD");
  });

  it("the off button exists only while on", () => {
    expect(canTurnOff("on")).toBe(true);
    expect(canTurnOff("off")).toBe(false);
    expect(canTurnOff("halted")).toBe(false);
  });
});

describe("verdicts and actions", () => {
  it("maps every verdict to a tag and an Indonesian word, unknown falls back", () => {
    expect(verdictTag("applied")).toBe("ok");
    expect(verdictTag("rejected")).toBe("fail");
    expect(verdictTag("skipped")).toBe("skip");
    expect(verdictTag("failed")).toBe("danger");
    expect(verdictTag("new")).toBe("info");
    expect(verdictWord("rejected")).toBe("DITOLAK");
    expect(verdictWord("odd")).toBe("ODD");
    expect(actionWord("pause")).toBe("jeda");
    expect(actionWord("hold")).toBe("tahan");
    expect(actionWord("teleport")).toBe("teleport");
  });

  it("system rows have Indonesian labels and are told apart from model proposals", () => {
    expect(actionWord("skip")).toBe("siklus dilewati");
    expect(actionWord("halt")).toBe("berhenti");
    expect(actionWord("off")).toBe("dimatikan");
    expect(actionWord("invalid_output")).toBe("output model ditolak");
    expect(actionWord("restart")).toBe("restart daemon");
    for (const action of ["skip", "halt", "off", "invalid_output", "restart"]) expect(isSystemRow({ action })).toBe(true);
    for (const action of ["activate", "pause", "tune", "backtest", "hold", "teleport"]) expect(isSystemRow({ action })).toBe(false);
    expect(reasonText({ reason: null, detail: "pending_fees: 1" })).toBe("pending_fees: 1");
    expect(reasonText({ reason: "why", detail: "x" })).toBe("why");
    expect(reasonText({ reason: null, detail: null })).toBe("");
  });

  it("codes that name prototype members are shown verbatim, never as functions", () => {
    for (const code of ["constructor", "toString", "__proto__", "hasOwnProperty"]) {
      expect(actionWord(code)).toBe(code);
      expect(verdictWord(code)).toBe(code.toUpperCase());
      expect(stateWord(code)).toBe(code.toUpperCase());
      expect(verdictTag(code)).toBe("info");
    }
  });
});

describe("quota", () => {
  it("percent clamps and a max of 0 is full", () => {
    expect(quotaPct(1, 5)).toBe(20);
    expect(quotaPct(9, 5)).toBe(100);
    expect(quotaPct(0, 0)).toBe(100);
    expect(quotaPct(-1, 5)).toBe(0);
    expect(quotaText(2, 6)).toBe("2 / 6");
  });
});

describe("params", () => {
  it("dotted paths stay, nested objects flatten, arrays and nulls are JSON", () => {
    expect(paramLines({ "signals.rsi.period": 16, "stop.mult": "1.8" })).toEqual(["signals.rsi.period = 16", "stop.mult = 1.8"]);
    expect(paramLines({ mode: "walkforward", grid: { "signals.band.k": ["1.5", "2"] }, x: null })).toEqual(["mode = walkforward", 'grid.signals.band.k = ["1.5","2"]', "x = null"]);
    expect(paramLines(null)).toEqual([]);
    expect(hasDetail({ params: null, detail: null })).toBe(false);
    expect(hasDetail({ params: null, detail: "cooldown" })).toBe(true);
  });
});

describe("settings", () => {
  it("enabling = enabled false → true in the patch; disabling or unchanged is not", () => {
    expect(enablesAutopilot([{ path: "autopilot.enabled", value: true }], false)).toBe(true);
    expect(enablesAutopilot([{ path: "autopilot.enabled", value: false }], true)).toBe(false);
    expect(enablesAutopilot([{ path: "autopilot.max_active", value: 4 }], false)).toBe(false);
    expect(enablesAutopilot([{ path: "autopilot.enabled", value: true }], true)).toBe(false);
  });

  it("autopilot.enabled (true_loosens): on loosens (staged on a running profile), off tightens", () => {
    const field = { path: "autopilot.enabled", label: "x", kind: "bool", unit: null, min: null, max: null, choices: null, description: "", direction: "true_loosens", limit_kind: "risk", apply: "restart", value: false, default: false, in_file: true };
    expect(classify(field, true, true)[0]).toMatchObject({ direction: "loosens", staged: true });
    expect(classify({ ...field, value: true }, false, true)[0]).toMatchObject({ direction: "tightens", staged: false });
  });

  it("labels, section title and units of the autopilot group are Indonesian", () => {
    expect(fieldLabel("autopilot.enabled", "Autopilot enabled")).toBe("Autopilot menyala");
    expect(fieldLabel("autopilot.stop_on_drawdown_pct", "x")).toBe(a1.labels["autopilot.stop_on_drawdown_pct"]);
    expect(sectionTitle("autopilot", "Autopilot (LLM)")).toBe("Autopilot");
    expect(unitText("min")).toBe("menit");
    expect(unitText("h")).toBe("jam");
    expect(unitText("pct")).toBe("%");
  });

  it("the warning names every guard the spec requires", () => {
    const text = a1.settings.lines.join(" ");
    for (const word of ["SEMUA profil", "uang sungguhan", "batas risiko", "allowlist", "kunci", "kill switch", "mode profil", "30 menit", "rekonsiliasi", "rugi hari ini", "drawdown"]) expect(text).toContain(word);
  });
});

describe("autopilot-off action", () => {
  it("is risk-reducing but typed; outcome and refusal codes are translated", () => {
    expect(ACTION_POLICY["autopilot-off"]).toEqual({ risk: "reduce", typed: true, reason: false });
    expect(outcomeText("autopilot-off", "turned_off")).toContain("Autopilot dimatikan");
    expect(outcomeText("autopilot-off", "zzz")).toContain("zzz");
    expect(outcomeText("autopilot-off", "already_off")).toContain("sudah mati");
    expect(errorText("refused", "unavailable")).toContain("belum tersedia");
  });
});

describe("autopilot-run-now action", () => {
  it("is typed (the LLM may act right after); outcome and refusal codes are translated", () => {
    expect(ACTION_POLICY["autopilot-run-now"]).toEqual({ risk: "neutral", typed: true, reason: false });
    expect(outcomeText("autopilot-run-now", "requested")).toContain("Siklus diminta");
    for (const code of ["autopilot_not_on", "not_scheduled", "cycle_running", "too_soon"]) expect(errorText("refused", code)).not.toContain(code);
  });

  it("the button is blocked with a reason unless the server allows it; a missing field blocks too", () => {
    expect(runNowBlock({ state: "on", run_now: { allowed: true, code: null, available_at: null } })).toBeNull();
    expect(runNowBlock({ state: "on", run_now: { allowed: false, code: "cycle_running", available_at: null } })).toBe(a1.runNow.blocked.cycle_running);
    expect(runNowBlock({ state: "on", run_now: { allowed: false, code: "too_soon", available_at: "2026-11-13T06:10:00Z" } })).toContain("13:10");
    expect(runNowBlock({ state: "on", run_now: { allowed: false, code: "zzz", available_at: null } })).toContain("zzz");
    expect(runNowBlock({ state: "halted" })).toBe(a1.runNow.blocked.autopilot_not_on);
    expect(runNowBlock({ state: "on" })).toBe(a1.runNow.blocked.unknown);
  });
});
