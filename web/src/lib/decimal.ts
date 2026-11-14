/**
 * Money, prices and quantities arrive as decimal strings and never pass through a JS float.
 * Formatting works on the string (or on big.js for arithmetic), matching the Python side:
 * `,` thousands separator, `.` decimal point, IDR shown as whole rupiah.
 */
import Big from "big.js";

const DECIMAL_RE = /^[+-]?(\d+)(\.\d+)?$/;
const WHOLE_UNIT = new Set(["IDR"]);
const ROUND_HALF_EVEN = 2;

export type Sign = -1 | 0 | 1;

export function isDecimal(value: unknown): value is string {
  return typeof value === "string" && DECIMAL_RE.test(value.trim());
}

/** Parses a decimal string; returns null for anything that is not a plain decimal. */
export function toBig(value: string | null | undefined): Big | null {
  if (value == null || !isDecimal(value)) return null;
  return new Big(value.trim());
}

export function signOf(value: string | null | undefined): Sign {
  const n = toBig(value);
  if (n === null) return 0;
  const c = n.cmp(0);
  return c > 0 ? 1 : c < 0 ? -1 : 0;
}

function groupInt(int: string): string {
  return int.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

/** Groups thousands of a canonical decimal string without changing its digits. */
function group(text: string): string {
  const negative = text.startsWith("-");
  const body = negative ? text.slice(1) : text;
  const [int = "0", frac] = body.split(".");
  const out = frac !== undefined ? `${groupInt(int)}.${frac}` : groupInt(int);
  return negative && !/^[0.,]+$/.test(out) ? `-${out}` : out;
}

function fixed(n: Big, dp: number): string {
  return n.round(dp, ROUND_HALF_EVEN).toFixed(dp);
}

/** Trailing zeros removed, no exponent notation: "0.05000" -> "0.05". */
export function normalize(value: string): string {
  const n = toBig(value);
  if (n === null) return value;
  const s = n.toFixed();
  return s.includes(".") ? s.replace(/\.?0+$/, "") : s;
}

export function isWholeUnit(currency: string): boolean {
  return WHOLE_UNIT.has(currency.toUpperCase());
}

/** Amount in the base currency: IDR whole, everything else two decimals. */
export function fmtAmount(value: string | null | undefined, currency = ""): string {
  const n = toBig(value);
  if (n === null) return "-";
  return group(fixed(n, isWholeUnit(currency) ? 0 : 2));
}

/** Signed amount: positive values get an explicit "+". */
export function fmtSigned(value: string | null | undefined, currency = ""): string {
  const n = toBig(value);
  if (n === null) return "-";
  const rounded = fixed(n, isWholeUnit(currency) ? 0 : 2);
  const text = group(rounded);
  return signOf(rounded) > 0 ? `+${text}` : text;
}

/** Price or quantity as given (normalised), grouped. */
export function fmtNum(value: string | null | undefined): string {
  if (value == null || !isDecimal(value)) return "-";
  return group(normalize(value));
}

/** Price: IDR-quoted pairs are whole rupiah; others keep their precision. */
export function fmtPrice(value: string | null | undefined, symbol = ""): string {
  const quote = symbol.split("/")[1]?.split(":")[0] ?? "";
  if (isWholeUnit(quote)) return fmtAmount(value, "IDR");
  return fmtNum(value);
}

/** Percentage string (already in percent units), `dp` decimals, optional sign. */
export function fmtPct(value: string | null | undefined, dp = 2, signed = false): string {
  const n = toBig(value);
  if (n === null) return "-";
  const text = group(fixed(n, dp));
  return signed && signOf(text) > 0 ? `+${text}%` : `${text}%`;
}

/** Cost in USD: LLM spend is often below a cent, so four decimals. */
export function fmtUsdSmall(value: string | null | undefined): string {
  const n = toBig(value);
  return n === null ? "-" : fixed(n, 4);
}

/**
 * used / limit as a percentage Big, or null when either side is missing or the limit is zero.
 * Not money: the result only drives meter width and its label.
 */
export function usagePct(used: string | null | undefined, limit: string | null | undefined): Big | null {
  const u = toBig(used);
  const l = toBig(limit);
  if (u === null || l === null || l.eq(0)) return null;
  return u.abs().div(l.abs()).times(100);
}

/** Clamp a percentage Big into [0, 100] and return a plain number for CSS widths only. */
export function widthPct(pct: Big | null): number {
  if (pct === null) return 0;
  if (pct.lt(0)) return 0;
  if (pct.gt(100)) return 100;
  return Number(pct.toFixed(2));
}

const TOKENS = new Intl.NumberFormat("id-ID", { notation: "compact", maximumSignificantDigits: 3 });

/** Token counts are plain integers (not money): 97658 -> "97,7 rb", 1016882 -> "1,02 jt". */
export function fmtTokens(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "-";
  return TOKENS.format(value);
}
