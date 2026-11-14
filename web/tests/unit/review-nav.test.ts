import { describe, expect, it } from "vitest";
import { COMMAND_WORDS, resolveCommand } from "../../src/app/terminal";
import { VIEWS, viewForPath, viewHref } from "../../src/app/views";

describe("REV and REG commands", () => {
  it("REV opens the trade review, REG the market regime (any case, optional GO)", () => {
    for (const raw of ["REV", "rev", "rev <go>", " Rev GO "]) {
      const t = resolveCommand(raw);
      expect(t?.kind, raw).toBe("view");
      if (t?.kind === "view") expect(t.view.id).toBe("review");
    }
    const reg = resolveCommand("reg");
    expect(reg?.kind).toBe("view");
    if (reg?.kind === "view") expect(reg.view.id).toBe("regime");
  });

  it("are listed in the unknown-command hint", () => {
    expect(COMMAND_WORDS).toContain("REV");
    expect(COMMAND_WORDS).toContain("REG");
  });

  it("have their own per-profile paths and unique hotkeys", () => {
    const review = VIEWS.find((v) => v.id === "review");
    const regime = VIEWS.find((v) => v.id === "regime");
    expect(review?.perProfile).toBe(true);
    expect(regime?.perProfile).toBe(true);
    expect(viewHref(review as NonNullable<typeof review>, "demo")).toBe("/tinjau/demo");
    expect(viewForPath("/regime/demo").id).toBe("regime");
    expect(new Set(VIEWS.map((v) => v.key)).size).toBe(VIEWS.length);
    expect(new Set(VIEWS.map((v) => v.letter)).size).toBe(VIEWS.length);
    expect(new Set(VIEWS.map((v) => v.path)).size).toBe(VIEWS.length);
  });

  it("neither is a phone bottom tab (they live behind Lainnya)", () => {
    expect(VIEWS.filter((v) => v.tab).map((v) => v.id)).toEqual(["overview", "trading", "risk", "system"]);
  });

  it("missing view resolves to a hint instead of a crash", () => {
    const t = resolveCommand("REV", VIEWS.filter((v) => v.id !== "review"));
    expect(t?.kind).toBe("missing");
  });
});
