/** Monitor Live pure state: feed merge/reset/pause, cycle strip, durations, event text. */
import { describe, expect, it } from "vitest";
import type { Activity, ActivityEvent } from "../../src/api/typesMonitor";
import { averageMs, describe as describeEvent, FEED_MAX, feedReducer, feedRows, fmtDuration, initialFeed, latestCycle, matches, perMinute, untilText } from "../../src/lib/monitor";

const T0 = Date.parse("2026-11-14T09:30:00.000Z");
const at = (ms: number) => new Date(T0 + ms).toISOString();

function ev(seq: number, x: Partial<ActivityEvent> = {}): ActivityEvent {
  return { seq, span: 0, phase: "point", kind: "data", name: "candles", at: at(seq * 100), status: "ok", duration_ms: null, attrs: {}, ...x };
}

function act(events: ActivityEvent[], x: Partial<Activity> = {}): Activity {
  return { boot: "b1", cursor: "c", reset: false, gap: false, more: false, capacity: 500, daemon: { available: true, code: null }, events, running: [], schedule: [], ...x };
}

describe("feed reducer", () => {
  it("appends only newer seqs, keeps at most FEED_MAX", () => {
    let s = feedReducer(initialFeed, { type: "data", data: act([ev(1), ev(2)]) });
    s = feedReducer(s, { type: "data", data: act([ev(2), ev(3)]) });
    expect(s.events.map((e) => e.seq)).toEqual([1, 2, 3]);
    const many = Array.from({ length: FEED_MAX + 50 }, (_, i) => ev(i + 4));
    s = feedReducer(s, { type: "data", data: act(many) });
    expect(s.events).toHaveLength(FEED_MAX);
    expect(s.events.at(-1)?.seq).toBe(FEED_MAX + 53);
  });

  it("a new boot or reset replaces the feed and flags it", () => {
    let s = feedReducer(initialFeed, { type: "data", data: act([ev(5), ev(6)]) });
    s = feedReducer(s, { type: "data", data: act([ev(1)], { boot: "b2" }) });
    expect(s.events.map((e) => e.seq)).toEqual([1]);
    expect(s.reset).toBe(true);
  });

  it("pause holds new events and resume appends them", () => {
    let s = feedReducer(initialFeed, { type: "data", data: act([ev(1)]) });
    s = feedReducer(s, { type: "pause" });
    s = feedReducer(s, { type: "data", data: act([ev(2), ev(3)]) });
    expect(s.events.map((e) => e.seq)).toEqual([1]);
    expect(s.held).toHaveLength(2);
    s = feedReducer(s, { type: "data", data: act([ev(3)]) });
    expect(s.held).toHaveLength(2);
    s = feedReducer(s, { type: "resume" });
    expect(s.events.map((e) => e.seq)).toEqual([1, 2, 3]);
    expect(s.held).toEqual([]);
  });

  it("daemon down keeps the feed and the schedule, clears running", () => {
    let s = feedReducer(initialFeed, { type: "data", data: act([ev(1)], { running: [ev(2, { phase: "start" })] }) });
    s = feedReducer(s, { type: "data", data: act([], { daemon: { available: false, code: "daemon_down" }, schedule: [{ name: "autopilot", schedule: "5m", next_run_at: null, last_status: null }] }) });
    expect(s.events).toHaveLength(1);
    expect(s.running).toEqual([]);
    expect(s.daemon?.code).toBe("daemon_down");
    expect(s.schedule).toHaveLength(1);
  });
});

describe("cycle strip", () => {
  const start = (seq: number, name: string, span: number) => ev(seq, { kind: "autopilot", phase: "start", name, span, status: null, attrs: { cycle: "ap-20261114T0930-3fa9c1", stage: 1 } });
  const end = (seq: number, name: string, span: number, status = "ok") => ev(seq, { kind: "autopilot", phase: "end", name, span, status, duration_ms: 600 });

  it("running LLM stage: two done, one running, two waiting", () => {
    const events = [start(1, "preconditions", 1), end(2, "preconditions", 1), start(3, "evidence", 2), end(4, "evidence", 2), start(5, "llm", 3)];
    const c = latestCycle(events, [events[4] as ActivityEvent]);
    expect(c?.stages.map((s) => s.state)).toEqual(["done", "done", "running", "waiting", "waiting"]);
    expect(c?.current).toBe(3);
  });

  it("invalid output stops at validation; the rest is not run", () => {
    const events = [start(1, "preconditions", 1), end(2, "preconditions", 1), start(3, "evidence", 2), end(4, "evidence", 2), start(5, "llm", 3), end(6, "llm", 3), start(7, "validate", 4), end(8, "validate", 4, "invalid_output")];
    const c = latestCycle(events, []);
    expect(c?.stages.map((s) => s.state)).toEqual(["done", "done", "done", "failed", "skipped"]);
    expect(c?.stages[3]?.status).toBe("invalid_output");
  });

  it("no cycle yet = null", () => {
    expect(latestCycle([ev(1)], [])).toBeNull();
  });
});

describe("text and time", () => {
  it("durations in Indonesian", () => {
    expect(fmtDuration(4200)).toBe("4,2 dtk");
    expect(fmtDuration(38_000)).toBe("38 dtk");
    expect(fmtDuration(293_000)).toBe("4 mnt 53 dtk");
    expect(fmtDuration(7_500_000)).toBe("2 j 05 mnt");
    expect(untilText(at(53_000), T0)).toBe("dalam 53 dtk");
    expect(untilText(at(-1000), T0)).toBe("jatuh tempo");
  });

  it("describes events from codes and numbers only", () => {
    const llm = describeEvent(ev(1, { kind: "llm", phase: "start", name: "autopilot", status: null, attrs: { model: "cc/claude-sonnet-5-5", prompt_tokens: 8404 } }));
    expect(llm.text).toBe("autopilot · cc/claude-sonnet-5-5 · prompt ~8.404 token");
    expect(llm.status).toBe("mulai");
    const risk = describeEvent(ev(2, { kind: "risk", name: "R18", status: "rejected", attrs: { side: "buy", qty: "0.00008", symbol: "BTC/USDT" } }));
    expect(risk.text).toBe("BUY 0.00008 BTC/USDT · ditolak R18");
    expect(risk.tone).toBe("bad");
    expect(describeEvent(ev(3, { kind: "strategy", name: "ema", status: "no_signal", attrs: { symbol: "BTC/USDT" } })).tone).toBe("muted");
  });

  it("filters, rate and averages", () => {
    expect(matches(ev(1), "all")).toBe(true);
    expect(matches(ev(1), "llm")).toBe(false);
    expect(perMinute([ev(1), ev(2, { at: at(-120_000) })], T0 + 1000)).toBe(1);
    const ends = [ev(1, { kind: "llm", name: "autopilot", phase: "end", duration_ms: 4000 }), ev(2, { kind: "llm", name: "autopilot", phase: "end", duration_ms: 6000 })];
    expect(averageMs(ends, "llm", "autopilot")).toEqual({ ms: 5000, n: 2 });
  });
});

describe("feed rows", () => {
  it("folds a finished start into its end (with the start's context) and keeps running starts", () => {
    const events = [
      ev(1, { kind: "strategy", name: "ema", phase: "start", span: 7, status: null, attrs: { symbol: "BTC/USDT" } }),
      ev(2, { kind: "strategy", name: "ema", phase: "end", span: 7, status: "no_signal", duration_ms: 100 }),
      ev(3, { kind: "llm", name: "chat", phase: "start", span: 8, status: null, attrs: { model: "m" } }),
    ];
    const rows = feedRows(events);
    expect(rows.map((r) => r.event.seq)).toEqual([3, 2]);
    expect(describeEvent(rows[1]?.event as ActivityEvent, rows[1]?.start).text).toBe("ema BTC/USDT · 0,1 dtk");
  });
});
