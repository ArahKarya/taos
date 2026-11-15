/** Pure helpers of the Data Hub screen (no React, unit-tested). */

const UNITS = ["B", "KB", "MB", "GB", "TB"] as const;

/** `148 MB`, `2,1 MB`: 1024-based, one decimal below 10, integers above (sizes only, never money). */
export function fmtBytes(bytes: number | null | undefined): string {
  if (bytes == null || !Number.isFinite(bytes) || bytes < 0) return "-";
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < UNITS.length - 1) {
    value /= 1024;
    unit += 1;
  }
  if (unit === 0) return `${Math.floor(value)} B`;
  const text = value < 10 ? value.toFixed(1).replace(".", ",") : String(Math.round(value));
  return `${text} ${UNITS[unit]}`;
}

/** Thousands separated with dots, Indonesian style. */
export function fmtCount(n: number | null | undefined): string {
  if (n == null || !Number.isFinite(n)) return "-";
  return String(Math.trunc(n)).replace(/\B(?=(\d{3})+(?!\d))/g, ".");
}
