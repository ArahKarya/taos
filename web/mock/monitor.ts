/**
 * Monitor Live mock (`GET activity`, SSE `activity`). Shapes from mock/fixtures/monitor (copies of
 * tests/fixtures/ui_api/monitor). Activity is a deterministic function of the wall clock: every
 * minute a candle fetch and one evaluation per strategy, every 5 minutes an autopilot cycle (five
 * stages, an LLM call of ~7 s), orders/risk and research now and then, and a backtest job always
 * running (each ends exactly when the next starts, so a test never lands in an idle gap). Values are invented; like the backend, no free text is ever sent.
 * A profile whose daemon is down answers `daemon.available: false` with the schedule only.
 */
import type { Job } from "../src/api/types";
import type { Activity, ActivityEvent, ActivityKind, AttrValue, ScheduleRow } from "../src/api/typesMonitor";
import type { ProfileDef } from "./profiles";
import { fail, ok, type MockResponse } from "./respond";

const MIN = 60_000;
const WINDOW_MIN = 12;
const BOOT = "5eed0b07";
const CAPACITY = 500;
const KIND_IDS: readonly ActivityKind[] = ["llm", "data", "strategy", "risk", "order", "autopilot", "backtest", "scheduler", "research"];

interface Planned {
  ms: number;
  kind: ActivityKind;
  name: string;
  phase: ActivityEvent["phase"];
  span: number;
  status: string | null;
  attrs: Record<string, AttrValue>;
  dur?: number;
}

type Span = Omit<Planned, "ms" | "phase" | "status" | "dur" | "span"> & { start: number; end: number; status: string; endAttrs?: Record<string, AttrValue> };

function cycleId(t: number): string {
  const d = new Date(t);
  const p = (n: number) => String(n).padStart(2, "0");
  return `ap-${d.getUTCFullYear()}${p(d.getUTCMonth() + 1)}${p(d.getUTCDate())}T${p(d.getUTCHours())}${p(d.getUTCMinutes())}-3fa9c1`;
}

/** Spans starting in minute `m` (epoch minutes). */
function spansOf(def: ProfileDef, m: number): Span[] {
  const t = m * MIN;
  const sym = def.symbols[0]?.symbol ?? "BTC/USDT";
  const venue = def.venues[0]?.name ?? "paper";
  const out: Span[] = [
    { kind: "data", name: "candles", start: t + 400, end: t + 582, status: "ok", attrs: { symbol: sym, timeframe: "1m", venue }, endAttrs: { count: 60 } },
    ...def.strategies.map((s, i): Span => ({ kind: "strategy", name: s, start: t + 1000 + i * 100, end: t + 1060 + i * 100, status: (m + i) % 9 === 0 ? "submitted" : "no_signal", attrs: { symbol: sym, timeframe: "1m" } })),
  ];
  if (m % 5 === 0) {
    const cycle = cycleId(t);
    const stage = (name: string, i: number, a: number, b: number, extra: Record<string, AttrValue> = {}): Span => ({ kind: "autopilot", name, start: t + a, end: t + b, status: "ok", attrs: { cycle, stage: i }, endAttrs: extra });
    out.push(
      { kind: "scheduler", name: "autopilot", start: t, end: t + 10_800, status: "ok", attrs: { slot: new Date(t).toISOString().slice(0, 16) } },
      stage("preconditions", 1, 2000, 2100, { code: "ok" }),
      stage("evidence", 2, 2100, 2700, { count: def.strategies.length + 7 }),
      stage("llm", 3, 2900, 10_300),
      { kind: "llm", name: "autopilot", start: t + 3000, end: t + 10_200, status: "ok", attrs: { model: "cc/claude-sonnet-5-5", prompt_tokens: 8404 }, endAttrs: { input_tokens: 8410, output_tokens: 212, fallback: false } },
      stage("validate", 4, 10_300, 10_350, { count: 1 }),
      stage("execute", 5, 10_400, 10_600, { count: 0 }),
    );
  }
  if (m % 3 === 0) {
    const rejected = m % 7 === 0;
    out.push({ kind: "risk", name: rejected ? "R18" : "approved", start: t + 30_000, end: t + 30_000, status: rejected ? "rejected" : "approved", attrs: { symbol: sym, side: "buy", role: "entry", qty: "0.00008", venue } });
    if (!rejected) out.push({ kind: "order", name: "entry", start: t + 30_050, end: t + 30_410, status: "FILLED", attrs: { symbol: sym, side: "buy", qty: "0.00008", venue } });
  }
  if (m % 4 === 0) out.push({ kind: "research", name: "web.search", start: t + 40_000, end: t + 41_200, status: m % 8 === 0 ? "rate_limited" : "ok", attrs: {}, endAttrs: { backend: "duckduckgo", items: 5, cached: false } });
  if (m % 10 === 0 && def.name === "demo") {
    out.push({ kind: "backtest", name: def.strategies[0] ?? "momentum", start: t + 25_000, end: t + 10 * MIN + 25_000, status: "done", attrs: { job: `bt-${(m % 65_536).toString(16).padStart(16, "0")}`, mode: "walkforward", limit_s: 1200 } });
  }
  return out;
}

function toEvents(spans: Span[], now: number): { events: Planned[]; running: Planned[] } {
  const events: Planned[] = [];
  const running: Planned[] = [];
  spans.forEach((s) => {
    // Stable while the window slides: start time and kind, never the position in the list.
    const span = s.start === s.end ? 0 : s.start * 10 + KIND_IDS.indexOf(s.kind);
    if (s.start > now) return;
    if (span === 0) {
      events.push({ ms: s.start, kind: s.kind, name: s.name, phase: "point", span: 0, status: s.status, attrs: s.attrs });
      return;
    }
    const start: Planned = { ms: s.start, kind: s.kind, name: s.name, phase: "start", span, status: null, attrs: s.attrs };
    events.push(start);
    if (s.end <= now) events.push({ ms: s.end, kind: s.kind, name: s.name, phase: "end", span, status: s.status, attrs: s.endAttrs ?? {}, dur: s.end - s.start });
    else running.push(start);
  });
  return { events, running };
}

/** Spans last at most 10.5 minutes: minutes before the window still feed its seq numbering. */
const LOOKBACK_MIN = 11;

/**
 * Every event of the window, seq ascending. seq = epoch minute x 100 + rank in that minute, so a
 * given event keeps its seq while the window slides and new events only ever get higher ones.
 */
function timeline(def: ProfileDef, now: number): { events: ActivityEvent[]; running: ActivityEvent[] } {
  const first = Math.floor(now / MIN) - WINDOW_MIN;
  const spans = Array.from({ length: WINDOW_MIN + LOOKBACK_MIN + 1 }, (_, i) => spansOf(def, first - LOOKBACK_MIN + i)).flat();
  const planned = toEvents(spans, now);
  const sorted = [...planned.events].sort((a, b) => a.ms - b.ms || a.span - b.span);
  const rank = new Map<number, number>();
  const seqOf = new Map<Planned, number>();
  for (const p of sorted) {
    const minute = Math.floor(p.ms / MIN);
    const r = (rank.get(minute) ?? 0) + 1;
    rank.set(minute, r);
    seqOf.set(p, minute * 100 + r);
  }
  const out = (p: Planned): ActivityEvent => ({ seq: seqOf.get(p) ?? 0, span: p.span, phase: p.phase, kind: p.kind, name: p.name, at: new Date(p.ms).toISOString(), status: p.status, duration_ms: p.dur ?? null, attrs: p.attrs });
  return { events: sorted.filter((p) => p.ms >= first * MIN).map(out), running: planned.running.map(out) };
}

export const encodeCursor = (seq: number): string => btoa(JSON.stringify(["activity", [BOOT, seq]])).replace(/=+$/, "");

function decodeCursor(raw: string): number | null {
  try {
    const v = JSON.parse(atob(raw)) as unknown;
    if (!Array.isArray(v) || v[0] !== "activity" || !Array.isArray(v[1])) return null;
    const seq = (v[1] as unknown[])[1];
    return typeof seq === "number" && Number.isInteger(seq) && seq >= 0 ? seq : null;
  } catch {
    return null;
  }
}

function schedule(jobs: readonly Job[]): ScheduleRow[] {
  return jobs
    .filter((j) => j.next_run_at !== null)
    .map((j) => ({ name: j.name, schedule: j.schedule, next_run_at: j.next_run_at, last_status: j.last_run?.status ?? null }))
    .sort((a, b) => (a.next_run_at ?? "").localeCompare(b.next_run_at ?? ""))
    .slice(0, 20);
}

const OFFLINE = { boot: null, cursor: null, reset: false, gap: false, more: false, capacity: 0, events: [], running: [] };

/** The activity answer for `after` (null = newest `limit`). */
export function activityOf(def: ProfileDef, jobs: readonly Job[], after: number | null, limit: number, now = Date.now()): Activity {
  if (!def.daemonRunning) return { ...OFFLINE, daemon: { available: false, code: "daemon_down" }, schedule: schedule(jobs) };
  const all = timeline(def, now);
  const newer = after === null ? all.events.slice(-limit) : all.events.filter((e) => e.seq > after).slice(0, limit);
  const last = newer.at(-1)?.seq ?? after ?? all.events.at(-1)?.seq ?? 0;
  const oldest = all.events[0]?.seq ?? 0;
  return {
    boot: BOOT, cursor: encodeCursor(last), reset: false, gap: after !== null && after < oldest - 1, more: after !== null && all.events.filter((e) => e.seq > after).length > limit,
    capacity: CAPACITY, daemon: { available: true, code: null }, events: newer, running: all.running, schedule: schedule(jobs),
  };
}

/** GET `activity` (null = not this module's route). */
export function read(def: ProfileDef, jobs: readonly Job[], rest: string, q: URLSearchParams, empty: boolean): MockResponse | null {
  if (rest !== "activity") return null;
  const limit = q.has("limit") ? Number(q.get("limit")) : 100;
  if (!Number.isInteger(limit) || limit < 1 || limit > 200) return fail(400, "bad_request", "limit must be an integer 1..200");
  const raw = q.get("cursor");
  const after = raw === null ? null : decodeCursor(raw);
  if (raw !== null && after === null) return fail(400, "bad_cursor", "cursor is not valid for this request");
  const data = activityOf(def, jobs, after, limit);
  return ok(empty ? { ...data, events: [], running: [], schedule: [] } : data);
}

/** Stateful `activity` source for one stream: what is new since the last tick. */
export function activityStreamTick(def: ProfileDef, jobs: () => readonly Job[]): () => ({ profile: string } & Activity) | null {
  let after: number | null = null;
  let last = "";
  return () => {
    const data = activityOf(def, jobs(), after, 200);
    after = data.daemon.available ? decodeCursor(data.cursor ?? "") : after;
    const state = JSON.stringify([data.running.map((r) => r.span), data.schedule, data.daemon]);
    if (data.events.length === 0 && state === last) return null;
    last = state;
    return { profile: def.name, ...data };
  };
}
