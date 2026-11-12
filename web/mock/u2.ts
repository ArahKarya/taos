/**
 * Invented mock data for the U2 screens, shaped like tests/fixtures/ui_api/u2 (copied to
 * mock/fixtures/u2). Deterministic per profile seed; the log grows with wall-clock time so the
 * live tail has something to tail. All names, numbers and texts are made up.
 */
import type {
  AgentMemory,
  AgentSession,
  AuditEvent,
  EventSignal,
  LogLine,
  PipelineRunDetail,
  Research,
  RunTask,
  StrategyDetail,
  StrategyLoadError,
} from "../src/api/typesU2";
import type { PipelineRun } from "../src/api/types";
import type { ProfileDef } from "./profiles";
import { iso, rng } from "./rand";

const SEC = 1000;
const MIN = 60 * SEC;
const HOUR = 60 * MIN;

/** One new mock log record every LOG_STEP_MS, LOG_HISTORY records before the mock started. */
export const LOG_STEP_MS = 1500;
const LOG_HISTORY = 1500;

const TEMPLATES: readonly [string, string, string][] = [
  ["INFO", "taos.scheduler", "job scan:{strat} slot {slot} ok (412 ms)"],
  ["INFO", "taos.marketdata.ws", "quote {sym} updated (websocket)"],
  ["INFO", "taos.risk.engine", "intent {sym} buy approved: 19 checks passed"],
  ["WARNING", "taos.risk.engine", "intent {sym} rejected by R9: asset exposure above limit"],
  ["INFO", "taos.oms", "order 7f2e filled qty=0.01 price=101.25"],
  ["INFO", "taos.oms.guardian", "stop {sym} re-armed (native)"],
  ["INFO", "taos.pipeline.runner", "task scan done; 3 candidates for the analyst"],
  ["WARNING", "taos.marketdata.ws", "websocket feed dropped; falling back to REST (key=***)"],
  ["ERROR", "taos.llm.provider", "provider timeout after 3 attempts (aux model); task marked failed"],
  ["INFO", "taos.core.loop", "session turn 4: 1 tool call, 812 tokens"],
  ["INFO", "taos.research.rss", "rss: 6 new items from example.com"],
  ["CRITICAL", "taos.oms.recon", "reconciliation failed: venue balance unreadable"],
  ["INFO", "taos.eval", "pnl snapshot written"],
  ["DEBUG", "taos.dashboard", "GET /api/v1/profiles/{profile}/overview 200 3 ms"],
];

const TRACEBACK = 'Traceback (most recent call last):\n  File "provider.py", line 214, in complete\n  File "http.py", line 88, in post\nTimeoutError: read timed out after 30 s';

function lineAt(def: ProfileDef, seq: number, t0: number): LogLine {
  const r = rng(def.seed * 7919 + seq);
  let pick = Math.floor(r() * TEMPLATES.length);
  // Errors are rarer than the template list suggests.
  if ((pick === 8 || pick === 11 || pick === 3) && r() > 0.35) pick = 0;
  const tpl = (TEMPLATES[pick] ?? TEMPLATES[0]) as [string, string, string];
  const sym = def.symbols[seq % def.symbols.length]?.symbol ?? "BTC/USDT";
  let message = tpl[2]
    .replace("{strat}", def.strategies[seq % def.strategies.length] ?? "-")
    .replace("{sym}", sym)
    .replace("{slot}", String(seq % 96))
    .replace("{profile}", def.name);
  if (seq % 29 === 0) message += " · context=skills/SKILL.md a long line that must stay readable on a 375 px phone without scrolling sideways";
  return {
    id: `1835201-${seq * 97}`,
    ts: iso(t0 + seq * LOG_STEP_MS).replace("Z", ".412000Z"),
    level: tpl[0],
    logger: tpl[1],
    session: tpl[1] === "taos.core.loop" ? `3f1c9a52-6d0e-4a51-9a3b-${String(seq).padStart(12, "0")}` : null,
    message,
    detail: tpl[0] === "ERROR" ? TRACEBACK : null,
    truncated: false,
  };
}

function lastSeq(startedAt: number, now: number): { t0: number; last: number } {
  const t0 = startedAt - LOG_HISTORY * LOG_STEP_MS;
  return { t0, last: Math.floor((now - t0) / LOG_STEP_MS) };
}

const LEVEL_RANK: Record<string, number> = { DEBUG: 10, INFO: 20, WARNING: 30, ERROR: 40, CRITICAL: 50 };

export interface LogQuery {
  level?: string | null;
  source?: string | null;
  q?: string | null;
}

export function logMatches(l: LogLine, f: LogQuery): boolean {
  if (f.level && (LEVEL_RANK[l.level ?? ""] ?? 0) < (LEVEL_RANK[f.level.toUpperCase()] ?? 0)) return false;
  if (f.source && l.logger !== f.source && !(l.logger ?? "").startsWith(`${f.source}.`)) return false;
  if (f.q && !`${l.message}\n${l.detail ?? ""}`.toLowerCase().includes(f.q.toLowerCase())) return false;
  return true;
}

/** GET /logs: newest first; the cursor is the seq to continue below (exclusive). Scan budget like the server. */
export function logPage(def: ProfileDef, startedAt: number, now: number, cursor: string | null, limit: number, f: LogQuery = {}) {
  const { t0, last } = lastSeq(startedAt, now);
  const top = cursor === null ? last : Number.parseInt(atob(cursor), 10) - 1;
  const lines: LogLine[] = [];
  let seq = top;
  const floor = Math.max(-1, top - 3000);
  for (; seq > floor && lines.length < limit; seq -= 1) {
    const l = lineAt(def, seq, t0);
    if (logMatches(l, f)) lines.push(l);
  }
  const next = seq >= 0 ? btoa(String(seq + 1)) : null;
  return { lines, next, scanLimited: seq === floor && seq >= 0 && lines.length < limit };
}

/** Records appended in (afterSeq, now], oldest first, for the stream's `log` event. */
export function logTail(def: ProfileDef, startedAt: number, now: number, afterSeq: number): { lines: LogLine[]; seq: number } {
  const { t0, last } = lastSeq(startedAt, now);
  const lines: LogLine[] = [];
  for (let seq = afterSeq + 1; seq <= last; seq += 1) lines.push(lineAt(def, seq, t0));
  return { lines, seq: last };
}

export function logHead(startedAt: number, now: number): number {
  return lastSeq(startedAt, now).last;
}

type Ev = Omit<AuditEvent, "profile" | "at"> & { minsAgo: number };

export function audit(def: ProfileDef, now: number): AuditEvent[] {
  const sym = def.symbols[0]?.symbol ?? "BTC/USDT";
  const venue = def.venues[0]?.name ?? "paper";
  const strat = def.strategies[0] ?? "-";
  const rows: Ev[] = [
    { id: "kill_switch:k2", minsAgo: 3, kind: "kill_switch", summary_code: "loss_limit_trip", actor: "breaker", venue, symbol: null, ref: { type: "kill_switch_event", id: "k2" }, fields: { scope: "venue", mode: "kill", action: "on", trigger: "R15" } },
    { id: "reconciliation:r9", minsAgo: 20, kind: "reconciliation", summary_code: "reconciliation_mismatch", actor: "system", venue, symbol: null, ref: { type: "reconciliation", id: "r9" }, fields: { status: "mismatch", diffs: 1 } },
    { id: "operator_order:i7", minsAgo: 30, kind: "operator_order", summary_code: "operator_order", actor: "operator", venue, symbol: sym, ref: { type: "order_intent", id: "i7" }, fields: { side: "sell", type: "market", qty: "0.01", reduce_only: true, outcome: "approved", failed_check: null, order_id: "o7" } },
    { id: "guardian:g3", minsAgo: 40, kind: "guardian", summary_code: "guardian_executed", actor: "guardian", venue, symbol: sym, ref: { type: "guardian_event", id: "g3" }, fields: { event: "executed", price: def.symbols[0]?.price ?? "1", position_id: "p1" } },
    { id: "tx_fee_waiver:solana-main:5Kx", minsAgo: 50, kind: "tx_fee_waiver", summary_code: "tx_fee_waived", actor: "operator", venue: "solana-main", symbol: "SOL/USDC", ref: { type: "tx_fee", id: "solana-main:5Kx" }, fields: { tx_id: "5Kx", reason: "RPC history pruned" } },
    { id: "risk_config:3b9e", minsAgo: 120, kind: "risk_config", summary_code: "risk_config_first_seen", actor: "system", venue: null, symbol: null, ref: { type: "risk_config", id: "3b9e" }, fields: { config_hash: "3b9e" } },
    { id: "strategy_curation:4", minsAgo: 180, kind: "strategy_curation", summary_code: "strategy_status_changed", actor: "curator", venue: null, symbol: null, ref: { type: "strategy_curation", id: "4" }, fields: { strategy: strat, verdict: "bad", status_before: "active", status_after: "watch", detail: "expectancy below zero over 30 trades" } },
    { id: `strategy_review:${strat}`, minsAgo: 540, kind: "strategy_review", summary_code: "strategy_activated", actor: "operator", venue: null, symbol: null, ref: { type: "strategy", id: strat }, fields: { strategy: strat, sha256_prefix: "9f2c4b1a77de" } },
    { id: "memory_proposal:2", minsAgo: 600, kind: "memory_proposal", summary_code: "memory_proposal_accepted", actor: "operator", venue: null, symbol: null, ref: { type: "memory_proposal", id: "2" }, fields: { status: "accepted", entry: "prefers tight stops on BTC" } },
    { id: "pipeline_run:run-41", minsAgo: 660, kind: "pipeline_run", summary_code: "pipeline_run_started", actor: "webhook", venue: null, symbol: null, ref: { type: "pipeline_run", id: "run-41" }, fields: { name: "scan-brief", trigger_kind: "webhook", status: "done" } },
    { id: "webhook_session:s1", minsAgo: 720, kind: "webhook_session", summary_code: "webhook_wake", actor: "webhook", venue: null, symbol: null, ref: { type: "agent_session", id: "s1" }, fields: { session_id: "s1", status: "ended" } },
    { id: "future:x1", minsAgo: 800, kind: "future_kind", summary_code: "some_future_code", actor: "system", venue: null, symbol: null, ref: null, fields: { detail: "a kind this UI does not know yet" } },
  ];
  const older: Ev[] = Array.from({ length: 70 }, (_, i): Ev => ({
    id: `kill_switch:old-${i}`,
    minsAgo: 900 + i * 47,
    kind: i % 2 ? "kill_switch" : "reconciliation",
    summary_code: i % 2 ? (i % 4 === 1 ? "kill_on" : "kill_off") : "reconciliation_error",
    actor: i % 2 ? "operator" : "system",
    venue,
    symbol: null,
    ref: i % 2 ? { type: "kill_switch_event", id: `old-${i}` } : { type: "reconciliation", id: `old-${i}` },
    fields: i % 2 ? { scope: "venue", mode: "kill", action: i % 4 === 1 ? "on" : "off", trigger: "operator" } : { status: "error", diffs: 0 },
  }));
  return [...rows, ...older].map(({ minsAgo, ...e }) => ({ ...e, profile: def.name, at: iso(now - minsAgo * MIN) }));
}

export const AUDIT_KINDS = ["guardian", "kill_switch", "memory_proposal", "operator_order", "pipeline_run", "reconciliation", "risk_config", "strategy_curation", "strategy_review", "tx_fee_waiver", "web_action", "webhook_session"];

const PLAYBOOK = `# {name}

**Masuk:** EMA 20 memotong ke atas EMA 50 pada candle {tf} yang sudah tertutup, DAN filter \`regime\` mengizinkan long:

- tren: close di atas EMA 200 dan EMA 200 tidak turun;
- volatilitas: persentil ATR(14) di pita 10–90%;
  - di luar pita: sinyal dicatat \`ignored\`.

**Keluar:** EMA 20 memotong ke bawah EMA 50, atau stop tersentuh.

## Ukuran

1. risiko 0,5% ekuitas per trade;
2. dipotong ke \`max_order_pct\` profil.

> Event hanya mengonfirmasi; tidak pernah membuka posisi sendiri.

\`\`\`yaml
- type: event
  role: filter
  min_confidence: "0.6"
\`\`\`

Rujukan: [catatan riset](https://example.invalid/riset) dan <https://example.invalid/b>.
HTML mentah tidak dirender: <script>alert("x")</script> <b>tebal?</b>
`;

export function strategyDetail(def: ProfileDef, name: string, now: number): StrategyDetail | null {
  if (!def.strategies.includes(name)) return null;
  const perp = def.venues[0]?.market === "perp";
  const tf = name === "momentum" ? "1h" : "4h";
  const markdown = PLAYBOOK.replace("{name}", name).replace("{tf}", tf);
  return {
    name,
    version: "1.2.0",
    description: `EMA 20/50 cross ${tf} with a regime filter (invented data)`,
    status: name === "mean-revert" ? "draft" : "active",
    pinned: name === "momentum",
    created_by: "operator",
    decision_mode: name === "funding-carry" ? "agent" : "script",
    timeframe: tf,
    schedule: "5 */4 * * *",
    symbols: def.symbols.map((x) => x.symbol),
    venues: def.venues.map((v) => v.name),
    sides: perp ? "both" : "long",
    leverage: perp ? "2" : null,
    signals: [
      { type: "ema_cross", role: "trigger", params: { fast: 20, slow: 50 } },
      { type: "regime", role: "filter", params: { trend_ema: 200, trend_slope_bars: 5, atr_period: 14, vol_lookback: null, vol_min_pct: "10", vol_max_pct: "90", er_period: 20, er_min: "0.25" } },
      { type: "event", role: "filter", params: { declared_role: "trigger", sources: [{ channel: "rss", url: "https://www.federalreserve.gov/feeds/press_all.xml" }, { channel: "calendar", url: "https://example.invalid/ff_calendar_thisweek.json" }], topic: "US macro and crypto ETF news", min_confidence: "0.6", ttl_minutes: 240, refresh_minutes: 60 } },
    ],
    stop: { type: "atr_stop", params: { period: 14, mult: "2" } },
    sizing: { type: "risk_per_trade", params: { pct: "0.5" } },
    risk_overrides: name === "mean-revert" ? {} : { max_asset_exposure_pct: "25", max_gross_exposure_pct: "50", max_order_pct: "2" },
    playbook: { markdown, bytes: markdown.length, truncated: false },
    review: name === "mean-revert" ? null : { reviewed_at: iso(now - 9 * HOUR), matches_file: name !== "funding-carry" },
    curation: [
      { evaluated_at: iso(now - 3 * HOUR), verdict: "good", status_before: "active", status_after: "active", detail: "expectancy positive over 30 trades" },
      { evaluated_at: iso(now - 27 * HOUR), verdict: "insufficient", status_before: "watch", status_after: "active", detail: "only 12 trades in window" },
    ],
    last_signal: { at: iso(now - 15 * MIN), symbol: def.symbols[0]?.symbol ?? "BTC/USDT", direction: "long", decision: "approved" },
    backtests: { persisted: false, note_code: "not_persisted" },
  };
}

export function strategyErrors(def: ProfileDef): StrategyLoadError[] {
  return def.name === "demo" ? [{ folder: "breakout-1h", file: "SKILL.md", error: "signals.0.slow: must be greater than fast (fast=50, slow=20)\nstop: Field required" }] : [];
}

export function events(def: ProfileDef, now: number): EventSignal[] {
  const strat = def.strategies[0] ?? "-";
  const mk = (i: number, bias: string, conf: string, ageMin: number, ttlMin: number): EventSignal => ({
    id: `e${i}`,
    strategy: strat,
    symbol: def.symbols[i % def.symbols.length]?.symbol ?? "BTC/USDT",
    bias,
    confidence: conf,
    classified_at: iso(now - ageMin * MIN),
    expires_at: iso(now - ageMin * MIN + ttlMin * MIN),
    active: ageMin < ttlMin,
    model: "claude-haiku",
    cost_usd: "0.0004",
    sources: [
      { id: "rss:1", channel: "rss", url: "https://example.com/news/etf-inflows", title: "ETF inflows hit a record" },
      { id: "calendar:7", channel: "calendar", url: null, title: "US CPI m/m (high impact)" },
    ].slice(0, i % 2 === 0 ? 2 : 1),
  });
  return [mk(1, "bullish", "0.72", 12, 240), mk(2, "neutral", "0.41", 55, 240), mk(3, "bearish", "0.66", 300, 240), mk(4, "bullish", "0.58", 1400, 240)];
}

export function research(def: ProfileDef, now: number): Research {
  return {
    channels: [
      { name: "web", tier: "builtin", actions: ["read"], domains: [], requires_secrets: [], optional_secrets: [], secrets_checked: false, status: "no_recorded_problem", cooldown: null, pauses: [] },
      { name: "github", tier: "builtin", actions: ["search", "read"], domains: ["github.com"], requires_secrets: [], optional_secrets: ["GITHUB_TOKEN"], secrets_checked: false, status: "no_recorded_problem", cooldown: null, pauses: [] },
      { name: "rss", tier: "builtin", actions: ["read"], domains: ["www.federalreserve.gov", "example.com"], requires_secrets: [], optional_secrets: [], secrets_checked: false, status: "paused", cooldown: null, pauses: [{ action: "read", backend: "http", code: "timeout", until: iso(now + 4 * MIN) }] },
      { name: "search", tier: "optional", actions: ["search"], domains: [], requires_secrets: ["EXA_API_KEY"], optional_secrets: [], secrets_checked: false, status: "cooldown", cooldown: { code: "rate_limited", until: iso(now + 11 * MIN) }, pauses: [] },
    ],
    budget: { max_calls: 20, window_minutes: 15, web_search: true },
    state_available: true,
    event_feeds: def.strategies.slice(0, 1).flatMap((strategy) =>
      def.symbols.slice(0, 2).map((x, i) => ({ strategy, symbol: x.symbol, last_attempt_at: iso(now - (12 + i * 40) * MIN), last_outcome: i === 0 ? "ok" : "empty", last_event_at: i === 0 ? iso(now - 12 * MIN) : null, last_bias: i === 0 ? "bullish" : null })),
    ),
  };
}

export function pipelineRun(run: PipelineRun): PipelineRunDetail {
  const created = Date.parse(run.created_at);
  const keys = run.tasks.map((t) => t.key);
  const tasks: RunTask[] = run.tasks.map((t, i) => {
    // First task is the root, the middle ones fan out from it, the last one joins them all.
    const last = i === run.tasks.length - 1;
    const middle = keys.slice(1, -1);
    const deps = i === 0 ? [] : last && middle.length > 0 ? middle : [keys[0] as string];
    const finished = t.status === "done" || t.status === "failed" ? created + (i + 1) * 21 * SEC : null;
    return {
      id: t.id,
      key: t.key,
      kind: t.kind,
      status: t.status,
      attempts: t.attempts,
      max_attempts: t.max_attempts,
      depends_on: deps,
      tolerate_failed: t.kind === "synthesis",
      created_at: run.created_at,
      updated_at: iso(finished ?? created + 5 * SEC),
      finished_at: finished ? iso(finished) : null,
      elapsed_s: finished ? Math.round((finished - created) / SEC) : null,
      error: t.status === "failed" ? (t.error ?? "provider timeout after 3 attempts") : null,
      proposal: t.kind === "synthesis" && t.status === "done" ? { text: "Watch BTC; wait for a retest of 66 800 before any long. ETH: no edge today.", label: "usulan, bukan order" } : null,
    };
  });
  const finishedAll = run.status === "done" || run.status === "failed" ? created + run.tasks.length * 21 * SEC : null;
  return {
    id: run.id,
    name: run.name,
    trigger: run.trigger,
    trigger_kind: run.trigger.split(":")[0] === "schedule" ? "schedule" : run.trigger.startsWith("cli") ? "cli" : "other",
    status: run.status,
    created_at: run.created_at,
    finished_at: finishedAll ? iso(finishedAll) : null,
    elapsed_s: finishedAll ? Math.round((finishedAll - created) / SEC) : null,
    counts: run.counts,
    cost: { per_task: false, note_code: "cost_not_per_task", llm_task: "pipeline" },
    tasks,
  };
}

export function agentSessions(def: ProfileDef, now: number): AgentSession[] {
  const strat = def.strategies[0] ?? null;
  const mk = (i: number, origin: string, minsAgo: number, durMin: number | null, status: string, parent: string | null): AgentSession => ({
    id: `s${i}-${def.name}`,
    origin,
    parent_id: parent,
    model: origin === "subagent" ? "claude-haiku" : "claude-sonnet",
    status,
    strategy: origin === "scheduler" || origin === "subagent" ? strat : null,
    started_at: iso(now - minsAgo * MIN),
    ended_at: durMin === null ? null : iso(now - minsAgo * MIN + durMin * MIN),
    input_tokens: 5200 + i * 911,
    output_tokens: 640 + i * 57,
    cost_usd: origin === "subagent" ? "0.0041" : `0.0${200 + i * 13}`,
    messages: 4 + (i % 5),
    tool_calls: i % 3 === 0 ? { succeeded: 3, failed: 1 } : { succeeded: 2 },
  });
  return [
    mk(1, "scheduler", 2, null, "active", null),
    mk(2, "subagent", 2, null, "active", `s1-${def.name}`),
    mk(3, "operator", 35, 4, "ended", null),
    mk(4, "webhook", 95, 1, "ended", null),
    mk(5, "gateway", 180, 2, "interrupted", null),
    mk(6, "scheduler", 240, 3, "ended", null),
    mk(7, "subagent", 239, 1, "ended", `s6-${def.name}`),
    mk(8, "subagent", 238, 1, "ended", `s6-${def.name}`),
    ...Array.from({ length: 30 }, (_, k) => mk(20 + k, "scheduler", 300 + k * 60, 2, "ended", null)),
  ];
}

export function agentMemory(now: number): AgentMemory {
  return {
    agent_notes: { entries: ["BTC spreads widen after 22:00 WIB", "Funding flips often around 07:00 WIB on HL", "Avoid entries in the 5 minutes before US CPI"], updated_at: iso(now - 2 * HOUR), truncated: false },
    operator_profile: { entries: ["prefers tight stops on BTC", "no trades on Friday after 21:00 WIB"], updated_at: iso(now - 10 * HOUR), truncated: false },
    proposals: { pending: 1 },
    last_review: { at: iso(now - 3 * HOUR), trades: 10, status: "done", detail: "2 notes added" },
  };
}
