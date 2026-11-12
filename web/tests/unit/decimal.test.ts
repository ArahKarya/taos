import { describe, expect, it } from "vitest";
import { fmtAmount, fmtNum, fmtPct, fmtPrice, fmtSigned, fmtUsdSmall, isDecimal, normalize, signOf, toBig, usagePct, widthPct } from "../../src/lib/decimal";

describe("decimal strings", () => {
  it("accepts only plain decimals (no exponent, no grouping)", () => {
    expect(isDecimal("1045.5")).toBe(true);
    expect(isDecimal("-0.25")).toBe(true);
    expect(isDecimal("1e5")).toBe(false);
    expect(isDecimal("1,000")).toBe(false);
    expect(isDecimal("")).toBe(false);
    expect(toBig("abc")).toBeNull();
  });

  it("formats amounts with two decimals and thousands separators", () => {
    expect(fmtAmount("1045.5", "USDT")).toBe("1,045.50");
    expect(fmtAmount("1234567.891", "USDT")).toBe("1,234,567.89");
    expect(fmtAmount(null)).toBe("-");
  });

  it("rounds half to even like the Python Decimal side", () => {
    expect(fmtAmount("0.125")).toBe("0.12");
    expect(fmtAmount("0.135")).toBe("0.14");
  });

  it("shows IDR as whole rupiah", () => {
    expect(fmtAmount("15000000.4", "IDR")).toBe("15,000,000");
    expect(fmtPrice("1068420000", "BTC/IDR")).toBe("1,068,420,000");
  });

  it("keeps price precision for non-IDR quotes and never uses float", () => {
    expect(fmtPrice("0.0001234", "PEPE/USDT")).toBe("0.0001234");
    expect(fmtNum("0.30000000000000000001")).toBe("0.30000000000000000001");
    expect(fmtNum("100.500")).toBe("100.5");
    expect(normalize("0.05000")).toBe("0.05");
  });

  it("signs PnL explicitly and never prints -0.00", () => {
    expect(fmtSigned("45.5")).toBe("+45.50");
    expect(fmtSigned("-0.25")).toBe("-0.25");
    expect(fmtSigned("-0.001")).toBe("0.00");
    expect(fmtSigned("0")).toBe("0.00");
    expect(fmtSigned("2500", "IDR")).toBe("+2,500");
  });

  it("detects sign from the string", () => {
    expect(signOf("-1")).toBe(-1);
    expect(signOf("0.000")).toBe(0);
    expect(signOf("3")).toBe(1);
    expect(signOf(null)).toBe(0);
  });

  it("formats percentages", () => {
    expect(fmtPct("4.954545454545454545454545455")).toBe("4.95%");
    expect(fmtPct("1.5", 2, true)).toBe("+1.50%");
    expect(fmtUsdSmall("0.1234")).toBe("0.1234");
    expect(fmtUsdSmall("5")).toBe("5.0000");
  });

  it("computes meter usage without floats and clamps widths", () => {
    expect(usagePct("1.71", "2")?.toFixed(1)).toBe("85.5");
    expect(usagePct("1", "0")).toBeNull();
    expect(usagePct(null, "3")).toBeNull();
    expect(widthPct(usagePct("5", "2"))).toBe(100);
    expect(widthPct(null)).toBe(0);
  });
});
