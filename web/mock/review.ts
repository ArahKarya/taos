/**
 * Review mock (`GET trade-review`, `GET regime`). Shapes from mock/fixtures/review (copies of
 * tests/fixtures/ui_api/review). Trades are a fixed, invented list per profile (aggregates are
 * computed from it, like the backend); regime rows are fixed per symbol. No free text is sent.
 */
import Big from "big.js";
import type { Regime, RegimeRow, ReviewStrategy, ReviewTrade, TradeReview } from "../src/api/typesReview";
import type { ProfileDef } from "./profiles";
import { fail, ok, type MockResponse } from "./respond";

const TIMEFRAMES = ["1m", "5m", "15m", "1h", "4h", "1d"];
const HOUR = 3_600_000;
const BASE = Date.UTC(2026, 10, 12, 8, 0, 0);
/** pnl, R (null = stop unknown), hold minutes, reason, long/short. */
const PLAN: ReadonlyArray<readonly [string, string | null, number, string, "long" | "short"]> = [
  ["12.4", "2", 190, "take_profit", "long"],
  ["-6.2", "-1", 45, "stop", "long"],
  ["3.1", null, 620, "close_agent", "long"],
  ["-6.0", "-1", 35, "stop", "short"],
  ["9.8", "1.6", 240, "close_agent", "long"],
  ["-2.4", null, 75, "close_operator", "long"],
  ["5.5", "1.1", 130, "take_profit", "short"],
  ["7.9", "1.3", 300, "close_agent", "long"],
];

const num = (b: Big | null): string | null => (b === null ? null : b.round(8).toString());

function trades(def: ProfileDef, empty: boolean): ReviewTrade[] {
  if (empty) return [];
  const symbols = def.symbols.length ? def.symbols : [{ symbol: "BTC/USDT", price: "100", dp: 2, venue: "", tick: "0.01" }];
  const names = def.strategies.length ? def.strategies : [null];
  return PLAN.map(([pnl, r, hold, reason, side], i) => {
    const sym = symbols[i % symbols.length] as (typeof symbols)[number];
    const entry = new Big(sym.price);
    const exit = side === "long" ? entry.plus(new Big(pnl)) : entry.minus(new Big(pnl));
    const closed = BASE - i * 5 * HOUR;
    return {
      id: `rv-${def.name}-${i}`,
      symbol: sym.symbol,
      strategy: i === 2 ? null : (names[i % names.length] ?? null),
      side,
      qty: "1",
      entry_price: entry.toString(),
      exit_price: exit.toString(),
      stop: r === null ? null : side === "long" ? entry.minus(Math.abs(Number(pnl)) / Math.abs(Number(r))).toString() : entry.plus(Math.abs(Number(pnl)) / Math.abs(Number(r))).toString(),
      opened_at: new Date(closed - hold * 60_000).toISOString().replace(/\.\d{3}Z$/, "Z"),
      closed_at: new Date(closed).toISOString().replace(/\.\d{3}Z$/, "Z"),
      hold_s: hold * 60,
      pnl,
      r_multiple: r,
      exit_reason: reason,
    };
  });
}

function strategies(list: readonly ReviewTrade[]): ReviewStrategy[] {
  const groups = new Map<string, ReviewTrade[]>();
  for (const t of list) groups.set(t.strategy ?? "-", [...(groups.get(t.strategy ?? "-") ?? []), t]);
  const rows = [...groups.entries()].map(([name, items]) => {
    const total = items.reduce((s, t) => s.plus(t.pnl), new Big(0));
    const wins = items.filter((t) => new Big(t.pnl).gt(0)).length;
    return { name, count: items.length, wins, win_rate_pct: new Big(wins).times(100).div(items.length).round(8).toString(), total_pnl: total.toString(), expectancy: total.div(items.length).round(8).toString() };
  });
  return rows.sort((a, b) => new Big(b.total_pnl).cmp(a.total_pnl) || a.name.localeCompare(b.name));
}

function streaks(chronological: readonly ReviewTrade[]): [number, number, number] {
  let bestW = 0;
  let bestL = 0;
  let run = 0;
  for (const t of chronological) {
    const p = new Big(t.pnl);
    run = p.gt(0) ? (run > 0 ? run + 1 : 1) : p.lt(0) ? (run < 0 ? run - 1 : -1) : 0;
    bestW = Math.max(bestW, run);
    bestL = Math.max(bestL, -run);
  }
  return [bestW, bestL, run];
}

function extreme(t: ReviewTrade | undefined) {
  return t ? { id: t.id, symbol: t.symbol, strategy: t.strategy, pnl: t.pnl } : null;
}

export function reviewOf(def: ProfileDef, empty: boolean, limit: number): TradeReview {
  const list = trades(def, empty).slice(0, limit);
  const n = list.length;
  const wins = list.filter((t) => new Big(t.pnl).gt(0));
  const losses = list.filter((t) => new Big(t.pnl).lt(0));
  const sum = (xs: readonly ReviewTrade[]) => xs.reduce((s, t) => s.plus(t.pnl), new Big(0));
  const rs = list.filter((t) => t.r_multiple !== null).map((t) => new Big(t.r_multiple as string));
  const [bestW, bestL, current] = streaks([...list].reverse());
  const byPnl = [...list].sort((a, b) => new Big(a.pnl).cmp(b.pnl));
  const lossSum = sum(losses).abs();
  return {
    count: n,
    window: limit,
    summary: {
      wins: wins.length,
      losses: losses.length,
      win_rate_pct: n ? num(new Big(wins.length).times(100).div(n)) : null,
      total_pnl: num(sum(list)),
      expectancy: n ? num(sum(list).div(n)) : null,
      profit_factor: lossSum.gt(0) ? num(sum(wins).div(lossSum)) : null,
      avg_win: wins.length ? num(sum(wins).div(wins.length)) : null,
      avg_loss: losses.length ? num(sum(losses).div(losses.length)) : null,
      avg_r: rs.length ? num(rs.reduce((s, r) => s.plus(r), new Big(0)).div(rs.length)) : null,
      avg_hold_s: n ? Math.floor(list.reduce((s, t) => s + t.hold_s, 0) / n) : null,
      worst: extreme(byPnl[0]),
      best: extreme(byPnl[byPnl.length - 1]),
      max_win_streak: bestW,
      max_loss_streak: bestL,
      current_streak: current,
    },
    by_strategy: strategies(list),
    trades: list,
  };
}

/** One fixed reading per symbol (rotating pattern): uptrend, downtrend, range, no data. */
const PATTERNS: readonly Omit<RegimeRow, "symbol" | "close">[] = [
  { ok: true, error: null, allowed: ["long"], rationale: "regime trend EMA50=64210.3 uptrend, ATR14 rank 58%, ER14=0.62 trending -> long", trend: "up", structure: "trend", rsi: "61.4", atr: "412.8", atr_pct: "0.61", atr_rank: "58", er: "0.62" },
  { ok: true, error: null, allowed: ["short"], rationale: "regime trend EMA50=3301.9 downtrend, ATR14 rank 71%, ER14=0.41 trending -> short", trend: "down", structure: "trend", rsi: "38.2", atr: "28.4", atr_pct: "0.89", atr_rank: "71", er: "0.41" },
  { ok: true, error: null, allowed: [], rationale: "regime trend EMA50=150.12 mixed, ATR14 rank 33%, ER14=0.14 ranging -> blocked", trend: "mixed", structure: "range", rsi: "49.7", atr: "1.9", atr_pct: "1.28", atr_rank: "33", er: "0.14" },
  { ok: true, error: null, allowed: ["long", "short"], rationale: "regime trend EMA50=0.5 uptrend, ATR14 rank 40%, ER14=0.55 trending -> long", trend: "up", structure: "trend", rsi: "55.0", atr: "0.02", atr_pct: "0.9", atr_rank: "40", er: "0.55" },
];

export function regimeOf(def: ProfileDef, timeframe: string, empty: boolean): Regime {
  const rows: RegimeRow[] = empty
    ? []
    : def.symbols.map((s, i) => ({ ...(PATTERNS[i % PATTERNS.length] as (typeof PATTERNS)[number]), symbol: s.symbol, close: s.price }));
  return {
    timeframe,
    short_capable: def.venues.some((v) => v.market === "perp"),
    spec: { trend_ema: 50, atr_period: 14, vol_lookback: 100, er_period: 14, er_min: "0.3", rsi_period: 14 },
    symbols: rows,
  };
}

/** GET `trade-review` / `regime` (null = not this module's route). */
export function read(def: ProfileDef, rest: string, q: URLSearchParams, empty: boolean): MockResponse | null {
  if (rest === "trade-review") {
    const limit = q.has("limit") ? Number(q.get("limit")) : 50;
    if (!Number.isInteger(limit) || limit < 1 || limit > 200) return fail(400, "bad_request", "limit must be an integer 1..200");
    return ok(reviewOf(def, empty, limit));
  }
  if (rest === "regime") {
    const tf = q.get("timeframe") ?? "1h";
    if (!TIMEFRAMES.includes(tf)) return fail(400, "bad_request", `timeframe must be one of ${TIMEFRAMES.join(", ")}`);
    return ok(regimeOf(def, tf, empty));
  }
  return null;
}
