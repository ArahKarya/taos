/** Pure helpers of the trade-review and market-regime screens (no React, unit-tested). */
import { rev } from "../i18n/review";
import { toBig } from "./decimal";

const DAY = 86_400;
const HOUR = 3600;

/** `1j 30m`: days (h), hours (j), minutes (m); null = unknown. */
export function holdText(seconds: number | null | undefined): string {
  if (seconds == null) return "-";
  const total = Math.max(0, Math.floor(seconds));
  const days = Math.floor(total / DAY);
  const hours = Math.floor((total % DAY) / HOUR);
  const minutes = Math.floor((total % HOUR) / 60);
  const parts: string[] = [];
  if (days) parts.push(`${days}h`);
  if (hours) parts.push(`${hours}j`);
  if (minutes || parts.length === 0) parts.push(`${minutes}m`);
  return parts.join(" ");
}

export function reasonLabel(code: string): string {
  return rev.reason[code] ?? code;
}

/** Running streak: positive = wins in a row, negative = losses in a row. */
export function streakText(n: number): string {
  if (n > 0) return `${rev.win} ${n}`;
  if (n < 0) return `${rev.loss} ${-n}`;
  return "-";
}

/** `+2.0R`; null when the stop was unknown at entry. */
export function rLabel(value: string | null | undefined): string {
  const n = toBig(value);
  if (n === null) return "-";
  return `${n.gt(0) ? "+" : ""}${n.toFixed(1)}R`;
}

/** The sides the regime allows AND the venue can open (spot never shorts). */
export function effectiveSides(allowed: readonly string[], shortCapable: boolean): string[] {
  return allowed.filter((side) => side === "long" || (side === "short" && shortCapable));
}

export function sidesText(sides: readonly string[]): string {
  if (sides.length === 0) return rev.blocked;
  return sides.map((s) => s.toUpperCase()).join(" + ");
}
