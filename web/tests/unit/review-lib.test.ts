import { describe, expect, it } from "vitest";
import { effectiveSides, holdText, rLabel, reasonLabel, sidesText, streakText } from "../../src/lib/review";

describe("holdText", () => {
  it("formats days, hours, minutes in Indonesian units", () => {
    expect(holdText(0)).toBe("0m");
    expect(holdText(45 * 60)).toBe("45m");
    expect(holdText(90 * 60)).toBe("1j 30m");
    expect(holdText(3600)).toBe("1j");
    expect(holdText(2 * 86_400 + 3 * 3600)).toBe("2h 3j");
    expect(holdText(null)).toBe("-");
  });
});

describe("reasonLabel", () => {
  it("maps the server codes and falls back to the code itself", () => {
    expect(reasonLabel("stop")).toBe("stop");
    expect(reasonLabel("take_profit")).toBe("take profit");
    expect(reasonLabel("close_agent")).toBe("tutup agent");
    expect(reasonLabel("close_operator")).toBe("tutup operator");
    expect(reasonLabel("close_guardian")).toBe("tutup guardian");
    expect(reasonLabel("weird_code")).toBe("weird_code");
  });
});

describe("streakText / rLabel", () => {
  it("shows the running streak with its sign spoken", () => {
    expect(streakText(3)).toBe("menang 3");
    expect(streakText(-2)).toBe("kalah 2");
    expect(streakText(0)).toBe("-");
  });
  it("R multiple is one decimal, signed; unknown stop is a dash", () => {
    expect(rLabel("2")).toBe("+2.0R");
    expect(rLabel("-1")).toBe("-1.0R");
    expect(rLabel("0.5")).toBe("+0.5R");
    expect(rLabel(null)).toBe("-");
  });
});

describe("regime sides", () => {
  it("spot never opens shorts: the effective sides drop them", () => {
    expect(effectiveSides(["long", "short"], false)).toEqual(["long"]);
    expect(effectiveSides(["short"], false)).toEqual([]);
    expect(effectiveSides(["long", "short"], true)).toEqual(["long", "short"]);
  });
  it("text says what is allowed or blocked, never colour only", () => {
    expect(sidesText([])).toBe("DIBLOKIR");
    expect(sidesText(["long"])).toBe("LONG");
    expect(sidesText(["long", "short"])).toBe("LONG + SHORT");
  });
});
