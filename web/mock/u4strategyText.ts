/**
 * Text side of the U4b mock: invented SKILL.md files, a small validator that mirrors the
 * server's error codes with line numbers, and a line diff with `@@` hunks. All values invented.
 */
import type { ValidateError } from "../src/api/typesU4";

export interface Front {
  name: string | null;
  status: string | null;
  created_by: string | null;
  version: string | null;
}

const TF: Record<string, string> = { momentum: "1h", "mean-revert": "15m", "funding-carry": "8h", "dca-guard": "1d", "ema-trend": "4h" };

export function skillText(name: string, status: string, symbols: string[], venues: string[], createdBy = "operator"): string {
  const tf = TF[name] ?? "4h";
  const fast = name === "mean-revert" ? 10 : 20;
  return [
    "---",
    `name: ${name}`,
    `description: EMA ${fast}/50 cross ${tf} with a regime filter (invented data)`,
    "version: 1.2.0",
    `status: ${status}`,
    `created_by: ${createdBy}`,
    `pinned: ${name === "momentum" ? "true" : "false"}`,
    "decision_mode: script",
    `timeframe: ${tf}`,
    'schedule: "5 */4 * * *"',
    `symbols: [${symbols.join(", ")}]`,
    `venues: [${venues.join(", ")}]`,
    "signals:",
    `  - { type: ema_cross, fast: ${fast}, slow: 50 }`,
    "  - { type: regime, trend_ema: 200, er_min: 0.25 }",
    "stop: { type: atr_stop, period: 14, mult: 2 }",
    "sizing: { type: risk_per_trade, pct: 0.5 }",
    "risk_overrides:",
    "  max_order_pct: 2",
    "---",
    `# ${name}`,
    "",
    "Masuk hanya saat EMA cepat memotong EMA lambat ke atas dan rezim tren naik.",
    "Keluar lewat stop ATR; tidak pernah menambah posisi yang rugi.",
    "",
  ].join("\n");
}

export const TEMPLATES = [
  { name: "ema-trend-4h", description: "Ikuti tren di timeframe 4 jam (EMA 20/50 + filter rezim)" },
  { name: "mean-revert-15m", description: "Mean reversion Bollinger di timeframe 15 menit" },
];

/** Profile limits the overrides may only tighten (invented, same for every mock profile). */
const LIMITS: Record<string, number> = { max_order_pct: 2, max_asset_exposure_pct: 25, max_gross_exposure_pct: 50, max_risk_per_trade_pct: 1 };
const STATUSES = new Set(["draft", "active", "watch", "archived"]);
const TIMEFRAMES = new Set(["1m", "5m", "15m", "1h", "4h", "8h", "1d"]);

/** Top-level `key: value` of the frontmatter, with 1-based line numbers. */
function frontLines(lines: string[], end: number): Map<string, { value: string; line: number }> {
  const out = new Map<string, { value: string; line: number }>();
  for (let i = 1; i < end; i += 1) {
    const m = /^([a-z_]+):\s*(.*)$/.exec(lines[i] ?? "");
    if (m?.[1]) out.set(m[1], { value: (m[2] ?? "").trim(), line: i + 1 });
  }
  return out;
}

export function frontOf(text: string): Front | null {
  const lines = text.split("\n");
  const end = lines.indexOf("---", 1);
  if (lines[0] !== "---" || end < 0) return null;
  const f = frontLines(lines, end);
  const v = (k: string) => f.get(k)?.value ?? null;
  return { name: v("name"), status: v("status"), created_by: v("created_by"), version: v("version") };
}

function signalErrors(lines: string[], end: number): ValidateError[] {
  const out: ValidateError[] = [];
  let idx = -1;
  let inSignals = false;
  for (let i = 1; i < end; i += 1) {
    const line = lines[i] ?? "";
    if (/^signals:/.test(line)) inSignals = true;
    else if (/^[a-z_]+:/.test(line)) inSignals = false;
    if (!inSignals || !/^\s+-/.test(line)) continue;
    idx += 1;
    const fast = /fast:\s*(\d+)/.exec(line);
    const slow = /slow:\s*(\d+)/.exec(line);
    const type = /type:\s*([a-z_]+)/.exec(line)?.[1] ?? "signal";
    if (fast && slow && Number(fast[1]) >= Number(slow[1])) {
      out.push({ code: "schema", message: `signals.${idx}.${type}: ${type} needs fast < slow (fast=${fast[1]}, slow=${slow[1]})`, line: i + 1, path: `signals.${idx}.${type}` });
    }
  }
  return out;
}

function overrideErrors(lines: string[], end: number): ValidateError[] {
  const out: ValidateError[] = [];
  const start = lines.findIndex((l, i) => i < end && /^risk_overrides:/.test(l));
  if (start < 0) return out;
  for (let i = start + 1; i < end && /^\s+/.test(lines[i] ?? ""); i += 1) {
    const m = /^\s+([a-z_]+):\s*([0-9.]+)/.exec(lines[i] ?? "");
    if (!m?.[1]) continue;
    const limit = LIMITS[m[1]];
    if (limit === undefined) out.push({ code: "risk_overrides", message: `unknown risk limit ${m[1]}`, line: i + 1, path: `risk_overrides.${m[1]}` });
    else if (Number(m[2]) > limit) out.push({ code: "risk_overrides", message: `risk override ${m[1]}=${m[2]} would loosen the profile limit ${limit}`, line: i + 1, path: `risk_overrides.${m[1]}` });
  }
  return out;
}

/** Same codes as the server (§2.6); `folder` checks `name`. */
export function validateText(text: string, folder: string | null): { errors: ValidateError[]; notes: string[]; front: Front | null } {
  const bytes = new TextEncoder().encode(text).length;
  if (bytes > 20_000) return { errors: [{ code: "too_large", message: `${bytes} bytes > 20000`, line: null, path: null }], notes: [], front: null };
  const lines = text.split("\n");
  const end = lines.indexOf("---", 1);
  if (lines[0] !== "---" || end < 0) return { errors: [{ code: "frontmatter", message: "SKILL.md must start with a --- fenced YAML frontmatter", line: 1, path: null }], notes: [], front: null };
  const f = frontLines(lines, end);
  const errors: ValidateError[] = [];
  const name = f.get("name");
  if (!name) errors.push({ code: "schema", message: "name: field required", line: 1, path: "name" });
  else if (folder && name.value !== folder) errors.push({ code: "name", message: `name ${name.value} is not the folder ${folder}`, line: name.line, path: "name" });
  const status = f.get("status");
  if (status && !STATUSES.has(status.value)) errors.push({ code: "schema", message: `status: must be draft, active, watch or archived`, line: status.line, path: "status" });
  const tf = f.get("timeframe");
  if (tf && !TIMEFRAMES.has(tf.value)) errors.push({ code: "schema", message: `timeframe: unknown ${tf.value}`, line: tf.line, path: "timeframe" });
  const sched = f.get("schedule");
  if (sched && sched.value.replace(/"/g, "").split(/\s+/).length !== 5) errors.push({ code: "schedule", message: "schedule: cron needs 5 fields", line: sched.line, path: "schedule" });
  errors.push(...signalErrors(lines, end), ...overrideErrors(lines, end));
  const notes = lines.some((l) => /type:\s*regime/.test(l)) ? ["regime: deterministic filter on closed candles"] : [];
  return { errors: errors.sort((a, b) => (a.line ?? 0) - (b.line ?? 0)), notes, front: frontOf(text) };
}

/** Replaces the value of the first `status:` line of the frontmatter. */
export function withStatus(text: string, status: string): string {
  return text.replace(/^status:.*$/m, `status: ${status}`);
}

/** Line diff (LCS) as a unified diff with 3 lines of context. */
export function unifiedDiff(a: string, b: string, fromLabel: string, toLabel: string): { diff: string; added: number; removed: number } {
  const x = a.split("\n");
  const y = b.split("\n");
  const n = x.length;
  const m = y.length;
  const lcs: number[][] = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i -= 1) for (let j = m - 1; j >= 0; j -= 1) (lcs[i] as number[])[j] = x[i] === y[j] ? (lcs[i + 1]?.[j + 1] ?? 0) + 1 : Math.max(lcs[i + 1]?.[j] ?? 0, lcs[i]?.[j + 1] ?? 0);
  const ops: { op: " " | "-" | "+"; text: string; a: number; b: number }[] = [];
  let i = 0;
  let j = 0;
  while (i < n || j < m) {
    if (i < n && j < m && x[i] === y[j]) ops.push({ op: " ", text: x[i++] ?? "", a: i, b: ++j });
    else if (j < m && (i >= n || (lcs[i]?.[j + 1] ?? 0) >= (lcs[i + 1]?.[j] ?? 0))) ops.push({ op: "+", text: y[j++] ?? "", a: i, b: j });
    else ops.push({ op: "-", text: x[i++] ?? "", a: i, b: j });
  }
  const changed = ops.map((o, k) => (o.op !== " " ? k : -1)).filter((k) => k >= 0);
  if (changed.length === 0) return { diff: "", added: 0, removed: 0 };
  const hunks: [number, number][] = [];
  for (const k of changed) {
    const last = hunks[hunks.length - 1];
    if (last && k - 3 <= last[1] + 3) last[1] = k;
    else hunks.push([k, k]);
  }
  const out = [`--- ${fromLabel}`, `+++ ${toLabel}`];
  for (const [s, e] of hunks) {
    const lo = Math.max(0, s - 3);
    const hi = Math.min(ops.length - 1, e + 3);
    const slice = ops.slice(lo, hi + 1);
    const aStart = slice.filter((o) => o.op !== "+").length ? (slice.find((o) => o.op !== "+")?.a ?? 0) : 0;
    const bStart = slice.filter((o) => o.op !== "-").length ? (slice.find((o) => o.op !== "-")?.b ?? 0) : 0;
    out.push(`@@ -${aStart},${slice.filter((o) => o.op !== "+").length} +${bStart},${slice.filter((o) => o.op !== "-").length} @@`);
    for (const o of slice) out.push(`${o.op}${o.text}`);
  }
  return { diff: `${out.join("\n")}\n`, added: ops.filter((o) => o.op === "+").length, removed: ops.filter((o) => o.op === "-").length };
}
