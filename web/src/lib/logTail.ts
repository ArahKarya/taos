/**
 * Pure state for the live log tail (`tail -f`): an in-memory ring buffer of the newest lines,
 * pause/resume, and the "N new lines" counter while the operator has scrolled up.
 *
 * DOM budget: the buffer keeps BUFFER_LINES lines; the view renders at most DOM_LINES of the
 * lines that match the filters (the newest ones) and marks each line `content-visibility: auto`,
 * so off-screen lines are skipped by layout and paint. No virtualiser: wrapped lines on a phone
 * have variable height, which a fixed-row virtualiser gets wrong.
 */
export const BUFFER_LINES = 5000;
export const DOM_LINES = 1000;

export type LogLevel = "DEBUG" | "INFO" | "WARNING" | "ERROR" | "CRITICAL";
export const LEVELS: readonly LogLevel[] = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"];

/** The four level toggles of the UI; CRITICAL rides with ERROR. */
export type LevelToggle = "DEBUG" | "INFO" | "WARN" | "ERROR";
export const LEVEL_TOGGLES: readonly LevelToggle[] = ["DEBUG", "INFO", "WARN", "ERROR"];

/** Lines without a parseable level (null in the API) are grouped with INFO. */
export function toggleOf(level: string | null): LevelToggle {
  const l = (level ?? "INFO").toUpperCase();
  if (l === "DEBUG") return "DEBUG";
  if (l === "INFO") return "INFO";
  if (l === "WARNING" || l === "WARN") return "WARN";
  return "ERROR";
}

export interface TailLine {
  id: string;
  level: string | null;
  source: string;
  message: string;
}

export interface TailState<L extends TailLine> {
  lines: readonly L[];
  /** Lines received while paused; appended on resume. */
  held: readonly L[];
  paused: boolean;
  /** Lines appended since the user scrolled away from the bottom. */
  unseen: number;
  atBottom: boolean;
  /** Lines dropped from the front of the buffer since the view opened. */
  dropped: number;
}

export type TailAction<L extends TailLine> =
  | { type: "append"; lines: readonly L[] }
  /** Older history (GET /logs next page), oldest first; ignored once the buffer is full. */
  | { type: "prepend"; lines: readonly L[] }
  | { type: "pause" }
  | { type: "resume" }
  | { type: "scrolled"; atBottom: boolean }
  | { type: "reset" };

export function initialTail<L extends TailLine>(): TailState<L> {
  return { lines: [], held: [], paused: false, unseen: 0, atBottom: true, dropped: 0 };
}

/** Append without duplicates (a poll may overlap the previous one) and cap the buffer. */
export function appendCapped<L extends TailLine>(existing: readonly L[], incoming: readonly L[], cap = BUFFER_LINES): { lines: L[]; added: number; dropped: number } {
  const seen = new Set(existing.slice(-Math.max(incoming.length * 2, 200)).map((l) => l.id));
  const fresh = incoming.filter((l) => !seen.has(l.id));
  const merged = [...existing, ...fresh];
  const dropped = Math.max(0, merged.length - cap);
  return { lines: dropped > 0 ? merged.slice(dropped) : merged, added: fresh.length, dropped };
}

export function tailReducer<L extends TailLine>(state: TailState<L>, action: TailAction<L>): TailState<L> {
  switch (action.type) {
    case "append": {
      if (action.lines.length === 0) return state;
      if (state.paused) {
        const held = appendCapped(state.held, action.lines);
        return { ...state, held: held.lines };
      }
      const r = appendCapped(state.lines, action.lines);
      if (r.added === 0) return state;
      return { ...state, lines: r.lines, unseen: state.atBottom ? 0 : state.unseen + r.added, dropped: state.dropped + r.dropped };
    }
    case "prepend": {
      if (state.lines.length >= BUFFER_LINES) return state;
      const seen = new Set(state.lines.map((l) => l.id));
      const fresh = action.lines.filter((l) => !seen.has(l.id));
      const room = BUFFER_LINES - state.lines.length;
      return fresh.length === 0 ? state : { ...state, lines: [...fresh.slice(Math.max(0, fresh.length - room)), ...state.lines] };
    }
    case "pause":
      return state.paused ? state : { ...state, paused: true };
    case "resume": {
      const r = appendCapped(state.lines, state.held);
      return { ...state, paused: false, held: [], lines: r.lines, unseen: state.atBottom ? 0 : state.unseen + r.added, dropped: state.dropped + r.dropped };
    }
    case "scrolled":
      if (state.atBottom === action.atBottom && (!action.atBottom || state.unseen === 0)) return state;
      return { ...state, atBottom: action.atBottom, unseen: action.atBottom ? 0 : state.unseen };
    case "reset":
      return initialTail<L>();
    default:
      return state;
  }
}

export interface TailFilter {
  levels: ReadonlySet<LevelToggle>;
  source: string;
  text: string;
}

export function lineMatches(line: TailLine, f: TailFilter): boolean {
  if (!f.levels.has(toggleOf(line.level))) return false;
  if (f.source && line.source !== f.source && !line.source.startsWith(`${f.source}.`)) return false;
  const q = f.text.trim().toLowerCase();
  if (q && !line.message.toLowerCase().includes(q) && !line.source.toLowerCase().includes(q)) return false;
  return true;
}

/** The newest `max` matching lines, oldest first (tail order). */
export function visibleLines<L extends TailLine>(lines: readonly L[], f: TailFilter, max = DOM_LINES): { rows: L[]; hidden: number } {
  const out: L[] = [];
  let matched = 0;
  for (let i = lines.length - 1; i >= 0; i -= 1) {
    const l = lines[i] as L;
    if (!lineMatches(l, f)) continue;
    matched += 1;
    if (out.length < max) out.push(l);
  }
  return { rows: out.reverse(), hidden: matched - Math.min(matched, max) };
}

/** Within this many pixels of the bottom counts as "at the bottom" (sub-pixel scroll, zoom). */
export const BOTTOM_SLACK_PX = 24;

export function isAtBottom(el: { scrollTop: number; scrollHeight: number; clientHeight: number }): boolean {
  return el.scrollHeight - el.scrollTop - el.clientHeight <= BOTTOM_SLACK_PX;
}

/** Distinct sources (logger names) in the buffer, sorted, for the source filter. */
export function sourcesOf(lines: readonly TailLine[]): string[] {
  return [...new Set(lines.map((l) => l.source))].sort();
}
