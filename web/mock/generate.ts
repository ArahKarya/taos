import Big from "big.js";
import type {
  Alert,
  Candle,
  CandleMarker,
  CandleSeries,
  Decision,
  EquityPoint,
  Fill,
  Job,
  KillEvent,
  LlmCosts,
  Order,
  Overview,
  Pipeline,
  Position,
  RiskCheck,
  RiskView,
  Signal,
  Strategy,
  Trade,
} from "../src/api/types";
import type { ProfileDef, SymbolDef } from "./profiles";
import { dec, iso, jitter, rng } from "./rand";

const MIN = 60_000;
const HOUR = 60 * MIN;

export interface ProfileData {
  def: ProfileDef;
  kills: KillEvent[];
  equity: EquityPoint[];
  positions: Position[];
  orders: Order[];
  trades: Trade[];
  fills: Fill[];
  decisions: Decision[];
  strategies: Strategy[];
  signals: Signal[];
  jobs: Job[];
  pipeline: Pipeline;
  llm: LlmCosts;
  risk: RiskView;
}

function equityCurve(def: ProfileDef, now: number): EquityPoint[] {
  const r = rng(def.seed);
  const points: EquityPoint[] = [];
  let value = new Big(def.equityStart);
  const step = new Big(def.equityStart).div(400);
  for (let t = now - 7 * 24 * HOUR; t <= now - 10 * MIN; t += 30 * MIN) {
    value = value.plus(jitter(r, dec(step), 2)).plus(step.div(12));
    points.push({ at: iso(t), equity: dec(value, 2), realized: dec(value.minus(def.equityStart), 2), unrealized: "0" });
  }
  return points;
}

function sideFor(i: number): "long" | "short" {
  return i % 2 === 0 ? "long" : "short";
}

function positions(def: ProfileDef, now: number): Position[] {
  if (def.name === "spot-live") return [];
  const perp = def.venues[0]?.market === "perp";
  return def.symbols.slice(0, 2).map((sym, i) => {
    const side = perp ? sideFor(i + 1) : "long";
    const entry = new Big(sym.price).times(side === "long" ? "0.985" : "1.012");
    const qty = perp ? (i === 0 ? "0.05" : "0.001") : i === 0 ? "0.035" : "0.6";
    const upnl = new Big(sym.price).minus(entry).times(qty).times(side === "long" ? 1 : -1);
    const stop = entry.times(side === "long" ? "0.97" : "1.03");
    const unprotected = def.name === "demo" && i === 1;
    return {
      id: `${sym.venue}:${sym.symbol}`,
      venue: sym.venue,
      symbol: sym.symbol,
      side,
      qty,
      avg_entry: dec(entry, sym.dp + 1),
      stop_price: unprotected ? null : dec(stop, sym.dp),
      stop_mode: unprotected ? null : perp ? "native" : "guardian",
      protected: !unprotected,
      leverage: perp ? "3" : null,
      liquidation_price: perp ? dec(entry.times(side === "long" ? "0.7" : "1.3"), sym.dp) : null,
      margin: perp ? dec(entry.times(qty).div(3)) : null,
      realized_pnl: "0",
      unrealized_pnl: dec(upnl, 4),
      strategy: def.strategies[i % def.strategies.length] ?? null,
      opened_at: iso(now - (5 + i * 7) * HOUR),
      updated_at: iso(now - 20_000),
      // perp profile: no fresh same-venue quote for the second symbol, as the API reports it
      mark_price: perp && i === 1 ? null : sym.price,
      mark_age_s: perp && i === 1 ? null : 2,
    };
  });
}

function orders(def: ProfileDef, pos: Position[], now: number): Order[] {
  return pos
    .filter((p) => p.protected)
    .map((p, i) => ({
      id: `o-${def.name}-${i + 1}`,
      client_order_id: `taos-${def.seed}${i}a`,
      venue_order_id: def.mode === "paper" ? null : `${88120 + i}`,
      venue: p.venue,
      symbol: p.symbol,
      role: "protective_stop",
      side: p.side === "long" ? "sell" : "buy",
      type: "stop_market",
      status: "SUBMITTED",
      qty: p.qty,
      filled_qty: "0",
      avg_price: null,
      limit_price: null,
      trigger_price: p.stop_price,
      reduce_only: true,
      origin: "guardian",
      strategy: p.strategy,
      parent_order_id: null,
      created_at: iso(now - (4 + i) * HOUR),
      updated_at: iso(now - (4 + i) * HOUR),
    }));
}

function trades(def: ProfileDef, now: number): { trades: Trade[]; fills: Fill[] } {
  const r = rng(def.seed + 1);
  const out: Trade[] = [];
  const fills: Fill[] = [];
  const count = def.name === "spot-live" ? 4 : 64;
  for (let i = 0; i < count; i += 1) {
    const sym = def.symbols[i % def.symbols.length] as SymbolDef;
    const closed = now - (i * 2.6 + 1) * HOUR - def.seed * 3 * MIN;
    const opened = closed - (1 + (i % 5)) * HOUR;
    const side = def.venues[0]?.market === "perp" ? sideFor(i) : "long";
    const entry = new Big(sym.price).times(new Big(1).plus(jitter(r, "0.03", 4)));
    const exit = entry.times(new Big(1).plus(jitter(r, "0.018", 4)).plus(i % 3 === 0 ? "-0.004" : "0.003"));
    const qty = def.base === "IDR" ? "0.002" : sym.symbol.startsWith("BTC") ? "0.01" : "0.25";
    const fee = entry.times(qty).times("0.001");
    const pnl = exit.minus(entry).times(qty).times(side === "long" ? 1 : -1).minus(fee.times(2));
    out.push({
      id: `t-${def.name}-${i + 1}`,
      venue: sym.venue,
      symbol: sym.symbol,
      strategy: def.strategies[i % def.strategies.length] ?? null,
      side,
      qty,
      entry_price: dec(entry, sym.dp),
      exit_price: dec(exit, sym.dp),
      opened_at: iso(opened),
      closed_at: iso(closed),
      realized_pnl: dec(pnl, def.base === "IDR" ? 0 : 4),
      fees: [{ asset: def.base, amount: dec(fee.times(2), def.base === "IDR" ? 0 : 6) }],
    });
    if (i < 8) {
      const entrySide = side === "long" ? "buy" : "sell";
      const exitSide = side === "long" ? "sell" : "buy";
      fills.push(
        { id: `f-${def.name}-${i}-x`, order_id: `o-x-${i}`, venue: sym.venue, symbol: sym.symbol, side: exitSide, role: "close", qty, price: dec(exit, sym.dp), fee: dec(fee, 6), fee_asset: def.base, at: iso(closed), strategy: def.strategies[0] ?? null },
        { id: `f-${def.name}-${i}-e`, order_id: `o-e-${i}`, venue: sym.venue, symbol: sym.symbol, side: entrySide, role: "entry", qty, price: dec(entry, sym.dp), fee: dec(fee, 6), fee_asset: def.base, at: iso(opened), strategy: def.strategies[0] ?? null },
      );
    }
  }
  fills.sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
  return { trades: out, fills };
}

/** Engine order as the real RiskEngine records it: SANITY first, COOLDOWN right after R1. */
export const CHECK_IDS = ["SANITY", "R1", "COOLDOWN", ...Array.from({ length: 18 }, (_, i) => `R${i + 2}`)];

const CATEGORY: Record<string, "policy" | "transient"> = { R4: "transient", R5: "transient", R7: "transient", R13: "transient" };

interface Failure {
  check: string;
  value: string;
  limit: string;
  detail: string;
}

const FAILURES: Failure[] = [
  { check: "R9", value: "41.2", limit: "40", detail: "committed asset exposure 41.2 > 40 (pct of equity)" },
  { check: "R15", value: "3.08", limit: "3", detail: "daily loss 3.08% reached the limit of 3%" },
  { check: "R18", value: "", limit: "", detail: "position-opening order needs attached_stop_loss" },
  { check: "R4", value: "14", limit: "10", detail: "price age (s) 14 > 10" },
  { check: "R3", value: "DOGE/USDT", limit: "", detail: "DOGE/USDT on paper is not on the allowlist" },
  { check: "R19", value: "1.84", limit: "1", detail: "loss at stop incl. fees 1.84 > 1 (pct of equity)" },
];

function passCheck(id: string, perp: boolean, reducing: boolean): RiskCheck {
  const base = { check: id, status: "passed" as const, category: CATEGORY[id] ?? "policy", value: "", limit: "", detail: "" };
  if (id === "SANITY") return { ...base, status: reducing ? "passed" : "skipped", detail: reducing ? "" : "opening order" };
  if (id === "COOLDOWN") return { ...base, category: "transient" };
  if ((id === "R11" || id === "R12") && !perp) return { ...base, status: "skipped", detail: "spot venue; no leverage" };
  if (reducing && ["R5", "R8", "R9", "R10", "R18", "R19"].includes(id)) {
    return { ...base, status: "skipped", detail: "not applied to risk-reducing orders" };
  }
  const values: Record<string, [string, string, string]> = {
    R1: ["off", "off", ""],
    R2: [perp ? "live_micro/ccxt" : "paper/paper", "", ""],
    R4: ["2", "10", "price age (s)"],
    R7: ["0.04", "0.5", "price deviation %"],
    R8: ["212.4", "500", "order notional"],
    R9: ["22.1", "40", "committed asset exposure"],
    R10: ["48.3", "100", "committed gross exposure"],
    R11: ["2.1", "3", "effective leverage"],
    R12: ["9.8", "3", "liquidation distance (ATR)"],
    R13: ["0.6", "5", "share of book depth %"],
    R14: ["1/min, 6/day", "", ""],
    R15: ["0.42", "3", "daily loss %"],
    R16: ["2.1", "10", "drawdown %"],
    R17: ["0.4120", "5", "LLM cost today (USD)"],
    R18: ["1.6", "1", "stop distance (ATR)"],
    R19: ["0.52", "1", "loss at stop incl. fees"],
  };
  const v = values[id];
  return v ? { ...base, value: v[0], limit: v[1], detail: v[2] } : base;
}

function decisions(def: ProfileDef, now: number): Decision[] {
  const perp = def.venues[0]?.market === "perp";
  const out: Decision[] = [];
  const count = def.name === "spot-live" ? 3 : 48;
  for (let i = 0; i < count; i += 1) {
    const sym = def.symbols[i % def.symbols.length] as SymbolDef;
    const failure = i % 3 === 0 ? FAILURES[(i / 3) % FAILURES.length] : undefined;
    const reducing = !failure && i % 5 === 4;
    const symbol = failure?.check === "R3" ? "DOGE/USDT" : sym.symbol;
    const checks = CHECK_IDS.map((id) => {
      if (failure && id === failure.check) {
        return { check: id, status: "failed" as const, category: CATEGORY[id] ?? "policy", value: failure.value, limit: failure.limit, detail: failure.detail };
      }
      return passCheck(id, perp, reducing);
    });
    const at = iso(now - (i * 47 + 3 + def.seed * 2) * MIN);
    const side = reducing ? "sell" : i % 4 === 1 && perp ? "sell" : "buy";
    out.push({
      id: `d-${def.name}-${i + 1}`,
      intent_id: `i-${def.name}-${i + 1}`,
      decided_at: at,
      outcome: failure ? "rejected" : "approved",
      failed_check: failure?.check ?? null,
      failure_category: failure ? (CATEGORY[failure.check] ?? "policy") : null,
      intent: {
        venue: sym.venue,
        symbol,
        side,
        type: i % 2 === 0 ? "market" : "limit",
        qty: sym.symbol.startsWith("BTC") ? "0.003" : "0.25",
        limit_price: i % 2 === 0 ? null : dec(new Big(sym.price).times("0.998"), sym.dp),
        trigger_price: null,
        stop_loss: failure?.check === "R18" || reducing ? null : dec(new Big(sym.price).times("0.97"), sym.dp),
        reduce_only: reducing,
        leverage: perp ? "2" : null,
        origin: reducing ? "guardian" : "agent",
        rationale: reducing ? null : i % 2 === 0 ? "breakout above the 24h high with rising volume" : "pullback to the 20-period mean inside an uptrend",
        created_at: at,
      },
      strategy: reducing ? null : (def.strategies[i % def.strategies.length] ?? null),
      order_id: failure ? null : `o-${def.name}-d${i}`,
      checks,
      config_hash: "3f9c1e7a",
    });
  }
  return out;
}

function strategiesAndSignals(def: ProfileDef, decs: Decision[]): { strategies: Strategy[]; signals: Signal[] } {
  const signals: Signal[] = decs.slice(0, 12).map((d, i) => ({
    id: `s-${def.name}-${i}`,
    at: d.decided_at,
    strategy: d.strategy ?? def.strategies[0] ?? "-",
    venue: d.intent.venue,
    symbol: d.intent.symbol,
    direction: d.intent.side === "buy" ? "long" : "short",
    strength: "0.7",
    source: "scan",
    rationale: d.intent.rationale,
    decision: d.outcome,
    failed_check: d.failed_check,
    reason: d.checks.find((c) => c.check === d.failed_check)?.detail ?? null,
  }));
  const strategies: Strategy[] = def.strategies.map((name) => ({
    name,
    version: "1.2.0",
    status: "active",
    decision_mode: "script",
    timeframe: "1h",
    schedule: "every 15 minutes",
    symbols: def.symbols.map((s) => s.symbol),
    venues: [],
    sides: "long",
    leverage: null,
    last_signal: signals[0] ? { at: signals[0].at, symbol: signals[0].symbol, direction: signals[0].direction, decision: signals[0].decision } : null,
  }));
  return { strategies, signals };
}

export function jobs(def: ProfileDef, now: number): Job[] {
  const mk = (name: string, schedule: string, everyMin: number, status: NonNullable<Job["last_run"]>["status"], detail = ""): Job => {
    const slot = Math.floor(now / (everyMin * MIN)) * everyMin * MIN;
    return {
      name,
      schedule,
      next_run_at: iso(slot + everyMin * MIN),
      updated_at: iso(slot),
      last_run: { status, slot: iso(slot), attempts: status === "error" ? 3 : 1, detail, started_at: iso(slot), finished_at: status === "running" ? null : iso(slot + 3_000) },
    };
  };
  return [
    mk("daily-summary", "0 17 * * *", 24 * 60, "ok"),
    mk("monitor:positions", "*/1 * * * *", 1, "running"),
    mk("pipeline-scan-brief", "30 8 * * *", 24 * 60, def.name === "demo" ? "error" : "ok", def.name === "demo" ? "provider timeout after 3 attempts" : ""),
    ...def.strategies.map((s) => mk(`scan:${s}`, "*/15 * * * *", 15, "ok")),
  ].sort((a, b) => a.name.localeCompare(b.name));
}

function pipeline(now: number): Pipeline {
  return {
    available: true,
    note: null,
    runs: [
      {
        id: "r-204",
        name: "scan-brief",
        trigger: "schedule:morning",
        status: "running",
        created_at: iso(now - 12 * MIN),
        counts: { done: 2, running: 1, pending: 1 },
        tasks: [
          { id: "k1", key: "scan", kind: "market_scan", status: "done", attempts: 1, max_attempts: 3, error: null },
          { id: "k2", key: "regime", kind: "regime_check", status: "done", attempts: 1, max_attempts: 3, error: null },
          { id: "k3", key: "brief", kind: "analyst_brief", status: "running", attempts: 2, max_attempts: 3, error: null },
          { id: "k4", key: "final", kind: "synthesis", status: "pending", attempts: 0, max_attempts: 3, error: null },
        ],
      },
      {
        id: "r-203",
        name: "scan-brief",
        trigger: "schedule:evening",
        status: "failed",
        created_at: iso(now - 14 * HOUR),
        counts: { done: 2, failed: 1 },
        tasks: [
          { id: "k1", key: "scan", kind: "market_scan", status: "done", attempts: 1, max_attempts: 3, error: null },
          { id: "k2", key: "brief", kind: "analyst_brief", status: "failed", attempts: 3, max_attempts: 3, error: "provider timeout" },
          { id: "k3", key: "final", kind: "synthesis", status: "done", attempts: 1, max_attempts: 3, error: null },
        ],
      },
      {
        id: "r-202",
        name: "scan-brief",
        trigger: "cli:2026-11-10T08:00",
        status: "done",
        created_at: iso(now - 26 * HOUR),
        counts: { done: 5 },
        tasks: [
          { id: "k1", key: "scan", kind: "market_scan", status: "done", attempts: 1, max_attempts: 3, error: null },
          { id: "k2", key: "btc", kind: "analyst_brief", status: "done", attempts: 1, max_attempts: 3, error: null },
          { id: "k3", key: "eth", kind: "analyst_brief", status: "done", attempts: 2, max_attempts: 3, error: null },
          { id: "k4", key: "sol", kind: "analyst_brief", status: "done", attempts: 1, max_attempts: 3, error: null },
          { id: "k5", key: "final", kind: "synthesis", status: "done", attempts: 1, max_attempts: 3, error: null },
        ],
      },
    ],
    breakers: [{ kind: "analyst_brief", state: "half_open", until: iso(now + 40 * MIN) }],
    proposal: { text: "Watch BTC; wait for a retest of the prior range high before adding exposure.", run_id: "r-202", at: iso(now - 26 * HOUR), label: "usulan, bukan order" },
  };
}

function llm(def: ProfileDef, now: number): LlmCosts {
  const r = rng(def.seed + 5);
  const days = Array.from({ length: 7 }, (_, i) => {
    const d = new Date(now - (6 - i) * 24 * HOUR + 7 * HOUR);
    const cost = new Big(Math.round(r() * 9000 + 1500)).div(10000);
    return { day: d.toISOString().slice(0, 10), cost_usd: dec(cost, 4), calls: Math.round(r() * 40 + 10) };
  });
  const total = days.reduce((acc, d) => acc.plus(d.cost_usd), new Big(0));
  const calls = days.reduce((acc, d) => acc + d.calls, 0);
  const today = days[days.length - 1];
  return {
    range: "7d",
    total_usd: dec(total, 4),
    calls,
    budget_today_usd: "5",
    spent_today_usd: today?.cost_usd ?? "0",
    by_day: days,
    by_model: [
      { model: "model-large", cost_usd: dec(total.times("0.71"), 4), calls: Math.round(calls * 0.3), input_tokens: 412_330, output_tokens: 38_120 },
      { model: "model-small", cost_usd: dec(total.times("0.29"), 4), calls: Math.round(calls * 0.7), input_tokens: 988_002, output_tokens: 61_904 },
    ],
    by_task: [
      { task: "scan", cost_usd: dec(total.times("0.48"), 4), calls: Math.round(calls * 0.6) },
      { task: "pipeline", cost_usd: dec(total.times("0.37"), 4), calls: Math.round(calls * 0.25) },
      { task: "monitor", cost_usd: dec(total.times("0.15"), 4), calls: Math.round(calls * 0.15) },
    ],
  };
}

function risk(def: ProfileDef, dailyUsed: string, ddUsed: string, ordersToday: number): RiskView {
  const perp = def.venues[0]?.market === "perp";
  return {
    limits: [
      { key: "daily_loss_pct", check: "R15", value: def.dailyLossLimit, unit: "pct", used: dailyUsed, note: null, note_code: null },
      { key: "max_drawdown_pct", check: "R16", value: def.ddLimit, unit: "pct", used: ddUsed, note: null, note_code: null },
      { key: "max_asset_exposure_pct", check: "R9", value: "40", unit: "pct", used: null, note: "Needs live prices; the daemon enforces this limit.", note_code: "needs_live_prices" },
      { key: "max_gross_exposure_pct", check: "R10", value: "100", unit: "pct", used: null, note: "Needs live prices; the daemon enforces this limit.", note_code: "needs_live_prices" },
      { key: "max_order_notional", check: "R8", value: "500", unit: "quote", used: null, note: "Checked per order by the Risk Engine.", note_code: null },
      { key: "max_leverage", check: "R11", value: perp ? "3" : "1", unit: "x", used: null, note: "Needs live prices; the daemon enforces this limit.", note_code: "needs_live_prices" },
      { key: "max_price_age_s", check: "R4", value: "10", unit: "s", used: null, note: "Checked per order by the Risk Engine.", note_code: null },
      { key: "max_orders_per_day", check: "R14", value: "20", unit: "count", used: String(ordersToday), note: null, note_code: null },
      { key: "max_orders_per_minute", check: "R14", value: "3", unit: "count", used: "0", note: null, note_code: null },
      { key: "llm_budget_usd", check: "R17", value: "5", unit: "usd", used: "0.4120", note: null, note_code: null },
      { key: "risk_per_trade_pct", check: "R19", value: "1", unit: "pct", used: null, note: "Checked per order by the Risk Engine.", note_code: null },
      { key: "require_stop_loss", check: "R18", value: "true", unit: "bool", used: null, note: null, note_code: null },
    ],
    allowlist: Object.fromEntries(def.venues.map((v) => [v.name, def.symbols.filter((s) => s.venue === v.name).map((s) => s.symbol)])),
    config_hash: "3f9c1e7a",
  };
}

function killEvents(def: ProfileDef, now: number): KillEvent[] {
  if (def.name === "spot-live") return [];
  const ev = (i: number, partial: Omit<KillEvent, "id">): KillEvent => ({ id: `k-${def.name}-${i}`, ...partial });
  const venue = def.venues[0]?.name ?? null;
  const out: KillEvent[] = [
    ev(4, { scope: "venue", venue, mode: "kill", action: "on", trigger: "R15", actor: "risk", at: iso(now - 37 * MIN) }),
    ev(3, { scope: "global", venue: null, mode: "kill", action: "off", trigger: "operator", actor: "operator", at: iso(now - 26 * HOUR) }),
    ev(2, { scope: "global", venue: null, mode: "panic", action: "on", trigger: "stop_failure", actor: "guardian", at: iso(now - 27 * HOUR) }),
    ev(1, { scope: "venue", venue, mode: "kill", action: "off", trigger: "operator", actor: "operator", at: iso(now - 3 * 24 * HOUR) }),
  ];
  return def.kill.active ? out : out.slice(1);
}

export function buildProfile(def: ProfileDef, now: number): ProfileData {
  const equity = equityCurve(def, now);
  const pos = positions(def, now);
  const { trades: tr, fills } = trades(def, now);
  const decs = decisions(def, now);
  const { strategies, signals } = strategiesAndSignals(def, decs);
  const dd = def.name === "hl-micro" ? "5.92" : "2.14";
  const daily = def.name === "hl-micro" ? "1.71" : def.name === "spot-live" ? "0" : "0.42";
  return {
    def,
    kills: killEvents(def, now),
    equity,
    positions: pos,
    orders: orders(def, pos, now),
    trades: tr,
    fills,
    decisions: decs,
    strategies,
    signals,
    jobs: jobs(def, now),
    pipeline: pipeline(now),
    llm: llm(def, now),
    risk: risk(def, daily, dd, 6),
  };
}

export function quotesFor(def: ProfileDef, now: number, wobble: number) {
  return def.symbols.map((s, i) => {
    const r = rng(def.seed * 100 + wobble + i);
    const last = new Big(s.price).plus(jitter(r, dec(new Big(s.tick).times(40)), 0));
    return {
      symbol: s.symbol,
      bid: dec(last.minus(s.tick)),
      ask: dec(last.plus(s.tick)),
      last: dec(last),
      at: iso(now - 2000),
      age_s: 2,
    };
  });
}

export function buildOverview(data: ProfileData, now: number, wobble: number): Overview {
  const { def } = data;
  const last = data.equity[data.equity.length - 1] as EquityPoint;
  const dayStart = data.equity[Math.max(0, data.equity.length - 48)] as EquityPoint;
  const r = rng(def.seed + wobble);
  const value = new Big(last.equity).plus(jitter(r, dec(new Big(def.equityStart).div(2000)), 2));
  const peak = data.equity.reduce((m, p) => (new Big(p.equity).gt(m) ? new Big(p.equity) : m), new Big(0));
  const unrealized = data.positions.reduce((acc, p) => acc.plus(p.unrealized_pnl ?? "0"), new Big(0));
  const alert = (code: string, severity: Alert["severity"], message: string, f: Partial<Alert> = {}): Alert => ({
    code,
    severity,
    message,
    venue: null,
    symbol: null,
    age_s: null,
    count: null,
    value: null,
    limit: null,
    mode: null,
    ...f,
  });
  const alerts: Alert[] = [];
  if (def.kill.active) {
    for (const [v, level] of Object.entries(def.kill.venues)) {
      alerts.push(alert("kill_switch_active", "critical", "The kill switch is on for this venue.", { venue: v, mode: level }));
    }
  }
  for (const p of data.positions.filter((x) => !x.protected)) {
    alerts.push(alert("unprotected_position", "critical", "An open position has no stop price.", { venue: p.venue, symbol: p.symbol }));
  }
  if (!def.daemonRunning) {
    alerts.push(alert("daemon_down", "warning", "No process holds the profile lock.", {}));
    alerts.push(alert("reconciliation_stale", "warning", "The latest reconciliation is older than the limit.", { venue: def.venues[0]?.name ?? null, age_s: 7200, limit: "300" }));
  }
  if (def.name === "hl-micro") {
    alerts.push(alert("daily_loss_near_limit", "warning", "The daily loss is close to its limit.", { value: "1.71", limit: def.dailyLossLimit }));
    alerts.push(alert("stale_quote", "warning", "A daemon quote is older than the limit.", { symbol: "BTC/USDC:USDC", age_s: 42, limit: "10" }));
  }
  const md = def.daemonRunning
    ? { available: true, reason: null, venue: def.venues[0]?.name ?? null, transport: { agent: "websocket", guardian: def.name === "hl-micro" ? "rest" : "websocket" }, quotes: quotesFor(def, now, wobble) }
    : { available: false, reason: "daemon is not running", venue: null, transport: null, quotes: [] };
  return {
    profile: def.name,
    mode: def.mode,
    base_currency: def.base,
    venues: def.venues,
    equity: {
      value: dec(value, 2),
      at: iso(now - 40_000),
      age_s: 40,
      realized: last.realized,
      unrealized: dec(unrealized, 4),
      day_start: dayStart.equity,
      peak: dec(peak, 2),
      pnl_today: dec(value.minus(dayStart.equity), 2),
      drawdown_pct: dec(peak.minus(value).div(peak).times(100), 6),
    },
    realized_pnl_total: dec(data.trades.reduce((a, t) => a.plus(t.realized_pnl ?? "0"), new Big(0)), 4),
    unrealized_pnl_total: dec(unrealized, 4),
    daily_loss: { used_pct: data.risk.limits[0]?.used ?? null, limit_pct: def.dailyLossLimit },
    drawdown: { used_pct: data.risk.limits[1]?.used ?? null, limit_pct: def.ddLimit },
    kill_switch: def.kill,
    daemon: { running: def.daemonRunning, pid: def.daemonRunning ? 4000 + def.seed : null },
    reconciliation: def.venues.map((v) => ({
      venue: v.name,
      status: def.name === "hl-micro" ? ("dust_only" as const) : ("ok" as const),
      at: iso(now - 95_000),
      age_s: def.daemonRunning ? 95 : 7200,
      diffs: def.name === "hl-micro" ? 1 : 0,
    })),
    market_data: md,
    llm: { spent_today_usd: data.llm.spent_today_usd, budget_today_usd: "5", unpriced_calls_today: def.name === "demo" ? 0 : 1, calls_today: 1, input_tokens_today: 10, output_tokens_today: 10 },
    counts: { open_positions: data.positions.length, open_orders: data.orders.length, strategies: data.strategies.length },
    alerts,
  };
}

export function buildCandles(data: ProfileData, symbol: string, timeframe: string, limit: number, now: number): CandleSeries {
  const def = data.def;
  const sym = def.symbols.find((s) => s.symbol === symbol);
  const tfMin: Record<string, number> = { "1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "2h": 120, "4h": 240, "6h": 360, "12h": 720, "1d": 1440 };
  const step = (tfMin[timeframe] ?? 60) * MIN;
  if (!sym) return { venue: def.venues[0]?.name ?? "", symbol, timeframe, source: "daemon_cache", candles: [], markers: [] };
  const r = rng(def.seed + symbol.length * 13 + step);
  const n = Math.min(limit, 160);
  const end = Math.floor(now / step) * step - step;
  const candles: Candle[] = [];
  const vol = new Big(sym.price).times("0.004").times(Math.sqrt(step / HOUR).toFixed(3));
  let close = new Big(sym.price).times("0.94");
  for (let i = n - 1; i >= 0; i -= 1) {
    const open = close;
    close = open.plus(jitter(r, dec(vol), 3)).plus(new Big(sym.price).times("0.0004"));
    const hi = (open.gt(close) ? open : close).plus(jitter(r, dec(vol.div(2)), 3).abs());
    const lo = (open.lt(close) ? open : close).minus(jitter(r, dec(vol.div(2)), 3).abs());
    candles.push({ open_time: iso(end - i * step), open: dec(open, sym.dp), high: dec(hi, sym.dp), low: dec(lo, sym.dp), close: dec(close, sym.dp), volume: dec(new Big(Math.round(r() * 900 + 100)).div(10), 1) });
  }
  const pos = data.positions.find((p) => p.symbol === symbol);
  const markers: CandleMarker[] = [];
  const at = (k: number) => candles[candles.length - k]?.open_time ?? null;
  const price = (k: number) => candles[candles.length - k]?.close ?? sym.price;
  markers.push({ kind: "entry", at: at(40), price: price(40), qty: "0.25", side: "buy", order_id: "o-e-1" });
  markers.push({ kind: "exit", at: at(28), price: price(28), qty: "0.25", side: "sell", order_id: "o-x-1" });
  if (pos) {
    markers.push({ kind: "entry", at: at(12), price: pos.avg_entry ?? price(12), qty: pos.qty, side: pos.side === "long" ? "buy" : "sell", order_id: "o-e-2" });
    if (pos.stop_price) markers.push({ kind: "stop", at: null, price: pos.stop_price, qty: pos.qty, side: pos.side === "long" ? "sell" : "buy", order_id: null });
  }
  return { venue: sym.venue, symbol, timeframe, source: "daemon_cache", candles, markers };
}
