/** Timestamps arrive as ISO-8601 UTC; the operator reads them in WIB (UTC+7), like the CLI. */
const WIB_OFFSET_MS = 7 * 60 * 60 * 1000;

function parse(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? null : d;
}

function pad(n: number): string {
  return String(n).padStart(2, "0");
}

function wibParts(d: Date) {
  const w = new Date(d.getTime() + WIB_OFFSET_MS);
  return {
    y: w.getUTCFullYear(),
    mo: pad(w.getUTCMonth() + 1),
    d: pad(w.getUTCDate()),
    h: pad(w.getUTCHours()),
    mi: pad(w.getUTCMinutes()),
    s: pad(w.getUTCSeconds()),
  };
}

/** "14:03:22" in WIB. */
export function fmtClock(iso: string | null | undefined): string {
  const d = parse(iso);
  if (!d) return "--:--:--";
  const p = wibParts(d);
  return `${p.h}:${p.mi}:${p.s}`;
}

/** "2026-11-12 14:03" in WIB. */
export function fmtDateTime(iso: string | null | undefined, seconds = false): string {
  const d = parse(iso);
  if (!d) return "-";
  const p = wibParts(d);
  return `${p.y}-${p.mo}-${p.d} ${p.h}:${p.mi}${seconds ? `:${p.s}` : ""}`;
}

/** Compact age in Indonesian units: "42s", "12m" (menit), "23j 28m" (jam), "2h 3j" (hari). Future = 0. */
export function fmtAgeSeconds(totalSeconds: number | null | undefined): string {
  if (totalSeconds == null || !Number.isFinite(totalSeconds)) return "-";
  const s = Math.max(Math.floor(totalSeconds), 0);
  if (s < 60) return `${s}s`;
  const minutes = Math.floor(s / 60);
  if (minutes < 60) return `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}j ${minutes % 60}m`;
  return `${Math.floor(hours / 24)}h ${hours % 24}j`;
}

export function ageSeconds(iso: string | null | undefined, now: number = Date.now()): number | null {
  const d = parse(iso);
  return d ? (now - d.getTime()) / 1000 : null;
}

export function fmtAge(iso: string | null | undefined, now: number = Date.now()): string {
  return fmtAgeSeconds(ageSeconds(iso, now));
}
