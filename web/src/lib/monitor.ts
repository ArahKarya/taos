/**
 * Pure state and text for Monitor Live: the activity feed (merge by seq, reset on a new daemon
 * boot, bounded, pause holds new events), the running cards, the autopilot cycle strip and the
 * Indonesian one-line description of an event. Nothing here touches the network or the DOM.
 */
import type { Activity, ActivityEvent, ActivityKind, ScheduleRow } from "../api/typesMonitor";
import { fmt } from "../i18n";
import { mon } from "../i18n/monitor";

/** Events kept in the browser (the daemon keeps 500); the list renders all of them. */
export const FEED_MAX = 300;

export interface FeedState {
  boot: string | null;
  cursor: string | null;
  events: readonly ActivityEvent[];
  held: readonly ActivityEvent[];
  paused: boolean;
  running: readonly ActivityEvent[];
  schedule: readonly ScheduleRow[];
  daemon: Activity["daemon"] | null;
  gap: boolean;
  reset: boolean;
  loaded: boolean;
}

export const initialFeed: FeedState = {
  boot: null, cursor: null, events: [], held: [], paused: false, running: [], schedule: [],
  daemon: null, gap: false, reset: false, loaded: false,
};

export type FeedAction = { type: "data"; data: Activity } | { type: "pause" } | { type: "resume" };

const tail = (list: readonly ActivityEvent[]) => list.slice(Math.max(0, list.length - FEED_MAX));

/** Newer events only (by seq), oldest first; a new boot starts the feed over. */
function merge(state: FeedState, data: Activity): Pick<FeedState, "events" | "held"> {
  const fresh = data.reset || (data.boot !== null && state.boot !== null && data.boot !== state.boot);
  if (fresh) return { events: tail(data.events), held: [] };
  const last = Math.max(0, ...state.events.map((e) => e.seq), ...state.held.map((e) => e.seq));
  const added = data.events.filter((e) => e.seq > last);
  if (state.paused) return { events: state.events, held: tail([...state.held, ...added]) };
  return { events: tail([...state.events, ...added]), held: state.held };
}

export function feedReducer(state: FeedState, action: FeedAction): FeedState {
  switch (action.type) {
    case "pause":
      return { ...state, paused: true };
    case "resume":
      return { ...state, paused: false, events: tail([...state.events, ...state.held]), held: [] };
    case "data": {
      const d = action.data;
      if (!d.daemon.available) return { ...state, daemon: d.daemon, schedule: d.schedule, running: [], loaded: true };
      const fresh = d.reset || (d.boot !== null && state.boot !== null && d.boot !== state.boot);
      return {
        ...state, ...merge(state, d), boot: d.boot, cursor: d.cursor ?? state.cursor, running: d.running,
        schedule: d.schedule, daemon: d.daemon, gap: state.gap || d.gap, reset: state.reset || fresh, loaded: true,
      };
    }
  }
}

// --- filters ---------------------------------------------------------------------------------

export const FILTERS = ["all", "llm", "data", "strategy", "risk", "order", "autopilot", "backtest", "research", "scheduler"] as const;
export type Filter = (typeof FILTERS)[number];

export const matches = (e: ActivityEvent, f: Filter): boolean => f === "all" || e.kind === f;

/** Events in the last minute (for the header rate). */
export function perMinute(events: readonly ActivityEvent[], now: number): number {
  return events.filter((e) => now - Date.parse(e.at) <= 60_000).length;
}

// --- time ------------------------------------------------------------------------------------

/** "0,4 dtk", "38 dtk", "4 mnt 53 dtk", "2 j 05 mnt" (Indonesian, decimal comma). */
export function fmtDuration(ms: number): string {
  const s = Math.max(0, ms) / 1000;
  if (s < 10) return `${s.toFixed(1).replace(".", ",")} dtk`;
  const total = Math.floor(s);
  if (total < 60) return `${total} dtk`;
  const m = Math.floor(total / 60);
  if (m < 60) return `${m} mnt ${String(total % 60).padStart(2, "0")} dtk`;
  return `${Math.floor(m / 60)} j ${String(m % 60).padStart(2, "0")} mnt`;
}

export function untilText(iso: string | null, now: number): string {
  if (!iso) return "-";
  const ms = Date.parse(iso) - now;
  if (!Number.isFinite(ms)) return "-";
  return ms <= 0 ? mon.due : fmt(mon.inTime, { t: fmtDuration(Math.ceil(ms / 1000) * 1000) });
}

export const elapsedMs = (e: ActivityEvent, now: number): number => Math.max(0, now - Date.parse(e.at));

/** Mean duration of the last `n` finished spans with this kind and name (null = none yet). */
export function averageMs(events: readonly ActivityEvent[], kind: ActivityKind, name: string, n = 10): { ms: number; n: number } | null {
  const done = events.filter((e) => e.kind === kind && e.name === name && e.phase === "end" && e.duration_ms !== null).slice(-n);
  if (done.length === 0) return null;
  return { ms: done.reduce((sum, e) => sum + (e.duration_ms ?? 0), 0) / done.length, n: done.length };
}

// --- autopilot cycle strip -------------------------------------------------------------------

export const STAGES = ["preconditions", "evidence", "llm", "validate", "execute"] as const;
export type StageState = "done" | "running" | "failed" | "waiting" | "skipped";

export interface Stage {
  name: (typeof STAGES)[number];
  state: StageState;
  status: string | null;
  durationMs: number | null;
  startedAt: string | null;
}

export interface Cycle {
  id: string;
  startedAt: string;
  stages: Stage[];
  /** 1-based index of the stage running now, or of the last one reached. */
  current: number;
}

function stageOf(name: Stage["name"], start: ActivityEvent | undefined, end: ActivityEvent | undefined, running: boolean): Stage {
  if (!start) return { name, state: "waiting", status: null, durationMs: null, startedAt: null };
  if (end) return { name, state: end.status === "ok" ? "done" : "failed", status: end.status, durationMs: end.duration_ms, startedAt: start.at };
  return { name, state: running ? "running" : "failed", status: null, durationMs: null, startedAt: start.at };
}

/** The newest autopilot cycle seen in the feed, its five stages matched start→end by span. */
export function latestCycle(events: readonly ActivityEvent[], running: readonly ActivityEvent[]): Cycle | null {
  const starts = [...events, ...running].filter((e) => e.kind === "autopilot" && e.phase === "start" && typeof e.attrs.cycle === "string");
  const last = starts.reduce<ActivityEvent | null>((a, e) => (!a || e.seq > a.seq ? e : a), null);
  if (!last) return null;
  const id = String(last.attrs.cycle);
  const mine = new Map(starts.filter((e) => e.attrs.cycle === id).map((e) => [e.name, e]));
  const ends = new Map(events.filter((e) => e.kind === "autopilot" && e.phase === "end").map((e) => [e.span, e]));
  const live = new Set(running.map((e) => e.span));
  const stages = STAGES.map((name) => {
    const start = mine.get(name);
    return stageOf(name, start, start ? ends.get(start.span) : undefined, start ? live.has(start.span) : false);
  });
  const stopped = stages.some((s) => s.state === "failed") || (!stages.some((s) => s.state === "running") && stages[4]?.state !== "waiting");
  const final = stopped ? stages.map((s) => (s.state === "waiting" ? { ...s, state: "skipped" as const } : s)) : stages;
  const reached = final.reduce((i, s, idx) => (s.state === "waiting" || s.state === "skipped" ? i : idx + 1), 1);
  const first = [...mine.values()].reduce((a, e) => (e.seq < a.seq ? e : a));
  return { id, startedAt: first.at, stages: final, current: reached };
}

// --- one-line text ---------------------------------------------------------------------------

const num = (v: unknown): string => (typeof v === "number" ? v.toLocaleString("id-ID") : String(v ?? ""));
const str = (v: unknown): string => (v === undefined || v === null ? "" : String(v));
const join = (...parts: string[]): string => parts.filter(Boolean).join(" · ");

export type Tone = "ok" | "bad" | "muted" | "warn" | "plain";

export interface Described {
  text: string;
  /** Status word shown after the text (a code or its translation), with its tone. */
  status: string;
  tone: Tone;
}

const BAD = new Set(["error", "failed", "rejected", "timeout", "VENUE_REJECTED", "halt", "llm_error", "invalid_output", "EXPIRED"]);
const QUIET = new Set(["no_signal", "ignored", "no_data", "duplicate", "skip", "cancelled", "hold"]);

export function toneOf(status: string | null): Tone {
  if (!status) return "plain";
  if (BAD.has(status)) return "bad";
  if (QUIET.has(status)) return "muted";
  if (status === "ok" || status === "approved" || status === "done" || status === "FILLED") return "ok";
  return "plain";
}

function statusWord(e: ActivityEvent): string {
  if (e.phase === "start") return mon.text.start;
  return e.status ?? (e.phase === "end" ? mon.text.done : "");
}

function dur(e: ActivityEvent): string {
  return e.duration_ms !== null ? fmtDuration(e.duration_ms) : "";
}

function bodyOf(e: ActivityEvent): string {
  const a = e.attrs;
  switch (e.kind) {
    case "llm":
      return e.phase === "start"
        ? join(e.name, str(a.model), fmt(mon.promptTokens, { n: num(a.prompt_tokens) }))
        : join(e.name, a.input_tokens !== undefined ? fmt(mon.text.tokens, { i: num(a.input_tokens), o: num(a.output_tokens) }) : "", a.fallback === true ? mon.text.fallback : "", str(a.error), dur(e));
    case "data":
      return join(e.name === "candles" ? fmt(mon.text.candles, { tf: str(a.timeframe), symbol: str(a.symbol) }) : e.name, str(a.venue), a.count !== undefined ? fmt(mon.text.count, { n: num(a.count) }) : "", str(a.error), dur(e));
    case "strategy":
      return join(`${e.name} ${str(a.symbol)}`.trim(), str(a.timeframe), str(a.error), dur(e));
    case "risk":
      return join(`${str(a.side).toUpperCase()} ${str(a.qty)} ${str(a.symbol)}`.trim(), e.status === "approved" ? mon.text.approved : fmt(mon.text.rejected, { check: e.name }), str(a.role));
    case "order":
      return join(`${e.name} ${str(a.side).toUpperCase()} ${str(a.qty)} ${str(a.symbol)}`.trim(), str(a.venue), e.phase === "start" ? mon.text.sent : dur(e));
    case "autopilot":
      return join(mon.stage[e.name] ?? e.name, str(a.cycle), a.count !== undefined ? `n=${num(a.count)}` : "", str(a.code), dur(e));
    case "backtest":
      return join(e.name, a.mode ? fmt(mon.text.mode, { m: str(a.mode) }) : "", str(a.job), dur(e));
    case "scheduler":
      return join(`${mon.text.job} ${e.name}`, str(a.error), dur(e));
    case "research":
      return join(e.name, str(a.backend), a.items !== undefined ? fmt(mon.text.items, { n: num(a.items) }) : "", a.cached === true ? mon.text.cached : "", dur(e));
  }
}

/** `start` = the span's start event: an end carries only its own numbers, the start the context. */
export function describe(e: ActivityEvent, start?: ActivityEvent): Described {
  const full = start ? { ...e, attrs: { ...start.attrs, ...e.attrs } } : e;
  if (e.kind === "risk") return { text: bodyOf(full), status: "", tone: e.status === "approved" ? "ok" : "bad" };
  return { text: bodyOf(full), status: statusWord(e), tone: e.phase === "start" ? "warn" : toneOf(e.status) };
}

export interface FeedRow {
  event: ActivityEvent;
  start?: ActivityEvent;
}

/**
 * One row per thing, newest first: points, finished spans (their end, with the start's context)
 * and spans still running (their start). A start whose end arrived is folded into that end.
 */
export function feedRows(events: readonly ActivityEvent[]): FeedRow[] {
  const starts = new Map(events.filter((e) => e.phase === "start").map((e) => [e.span, e]));
  const ended = new Set(events.filter((e) => e.phase === "end").map((e) => e.span));
  return events
    .filter((e) => !(e.phase === "start" && ended.has(e.span)))
    .map((e) => ({ event: e, start: e.phase === "end" ? starts.get(e.span) : undefined }))
    .reverse();
}
