import { describe, expect, it } from "vitest";
import { fmtBytes, fmtCount } from "../../src/lib/data";

describe("fmtBytes", () => {
  it("scales in 1024 steps", () => {
    expect(fmtBytes(0)).toBe("0 B");
    expect(fmtBytes(1023)).toBe("1023 B");
    expect(fmtBytes(2_100_000)).toBe("2,0 MB");
    expect(fmtBytes(148_000_000)).toBe("141 MB");
    expect(fmtBytes(5 * 1024 ** 3)).toBe("5,0 GB");
  });
  it("unknown or negative is a dash", () => {
    expect(fmtBytes(null)).toBe("-");
    expect(fmtBytes(-1)).toBe("-");
  });
});

describe("fmtCount", () => {
  it("groups thousands with dots", () => {
    expect(fmtCount(4799000)).toBe("4.799.000");
    expect(fmtCount(12)).toBe("12");
    expect(fmtCount(null)).toBe("-");
  });
});
