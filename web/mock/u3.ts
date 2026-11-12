/**
 * U3 mock: write actions with the server's checks (action header, JSON, idempotency key, typed
 * confirmation, reason, resume rules) over a small in-memory state. All values invented.
 *
 * Cookies: `taos_act=off` -> session cannot act (not an operator); `taos_act_fault=timeout`
 * -> the first send of every idempotency key answers 504 rpc_timeout (outcome unknown) and a
 * resend with the same key succeeds, so the "send again with the same key" path is testable.
 */
import type { AuditEvent } from "../src/api/typesU2";
import type { ActionResult, ActionState, BacktestJob, ChatMessage, FeeToWaive, MemoryProposal, ResumeRule } from "../src/api/typesU3";
import type { KillSwitch, PipelineRun } from "../src/api/types";
import { PROFILES, type ProfileDef } from "./profiles";
import { iso } from "./rand";

export const MOCK_IDENTITY = { login: "operator@example.com", device: "mock-laptop" };

export interface ActionReq {
  profile: string;
  rest: string;
  body: Record<string, unknown>;
  headers: Record<string, string>;
  cookies: Record<string, string>;
}

export interface ActionOut {
  status: number;
  code: string;
  message?: string;
  details?: Record<string, unknown>;
  data?: ActionResult;
}

interface ProfileState {
  kill: KillSwitch;
  /** Kill triggers per scope key, for the resume rules. */
  triggers: Record<string, string>;
  paused: Set<string>;
  audit: AuditEvent[];
  backtests: BacktestJob[];
  proposals: MemoryProposal[];
  fees: FeeToWaive[];
  chat: ChatMessage[];
  runs: PipelineRun[];
}

const MIN = 60_000;
const BACKTEST_MS = 8000;
const state = new Map<string, ProfileState>();
const idem = new Map<string, { body: string; out: ActionOut }>();
const faulted = new Set<string>();
let seq = 0;

function initial(def: ProfileDef, now: number): ProfileState {
  const triggers: Record<string, string> = {};
  for (const v of Object.keys(def.kill.venues)) triggers[v] = "R15";
  return {
    kill: { ...def.kill, venues: { ...def.kill.venues } },
    triggers,
    paused: new Set(),
    audit: [],
    backtests: def.strategies[0]
      ? [
          {
            id: `bt-${def.seed}1`,
            strategy: def.strategies[0],
            status: "done",
            params: { from: "2026-08-01", to: "2026-10-31", symbols: def.symbols.map((x) => x.symbol), timeframe: null },
            created_at: iso(now - 26 * 60 * MIN),
            started_at: iso(now - 26 * 60 * MIN + 2000),
            finished_at: iso(now - 26 * 60 * MIN + 95_000),
            progress: "1",
            actor: MOCK_IDENTITY.login,
            error_code: null,
            result: result(def, 0),
          },
        ]
      : [],
    proposals: [
      { id: `mp-${def.seed}a`, target: "operator_profile", entry: "operator wants no new positions on Friday after 21:00 WIB", created_at: iso(now - 50 * MIN), source_session: "s1-demo" },
      { id: `mp-${def.seed}b`, target: "agent_notes", entry: "funding on HL flips around 07:00 WIB; avoid opening carry trades in the hour before", created_at: iso(now - 130 * MIN), source_session: null },
    ],
    fees: [{ tx_id: "4Zp9mQ", venue: "solana-main", fee: "0.000105", fee_asset: "SOL", failed_at: iso(now - 95 * MIN), error: "slippage tolerance exceeded" }],
    runs: [],
    chat: [
      { id: "c1", role: "operator", text: "status singkat?", at: iso(now - 40 * MIN), author: "telegram", channel: "telegram" },
      { id: "c2", role: "agent", text: "Equity naik 0.4% hari ini. 2 posisi terbuka, tidak ada alert kritis. Strategi momentum menunggu sinyal 15m berikutnya.", at: iso(now - 40 * MIN + 9000), author: null, channel: "telegram" },
    ],
  };
}

function result(def: ProfileDef, n: number): BacktestJob["result"] {
  return {
    trades: 42 + n * 3,
    win_rate: "0.5476",
    total_return_pct: n % 2 ? "-1.82" : "6.41",
    max_drawdown_pct: "3.95",
    sharpe: "1.27",
    profit_factor: "1.48",
    fees: "18.42",
    final_equity: def.base === "IDR" ? "15961500" : "10641.20",
    base_currency: def.base,
  };
}

export function u3State(profile: string, now = Date.now()): ProfileState | null {
  const def = PROFILES.find((p) => p.name === profile);
  if (!def) return null;
  let st = state.get(profile);
  if (!st) {
    st = initial(def, now);
    state.set(profile, st);
  }
  return st;
}

export function resetU3(): void {
  state.clear();
  idem.clear();
  faulted.clear();
  seq = 0;
}

/** Kill state overlay for overview/stream (the U1 mock builds overviews from static defs). */
export function killOverlay(profile: string): KillSwitch | null {
  return state.get(profile)?.kill ?? null;
}

export function runsOverlay(profile: string): PipelineRun[] {
  return state.get(profile)?.runs ?? [];
}

export function auditOverlay(profile: string): AuditEvent[] {
  return state.get(profile)?.audit ?? [];
}

function nextWibMidnight(now: number): string {
  const wib = now + 7 * 60 * MIN;
  const day = Math.floor(wib / (24 * 60 * MIN)) + 1;
  return iso(day * 24 * 60 * MIN - 7 * 60 * MIN);
}

function resumeRule(st: ProfileState, key: string, now: number): ResumeRule {
  const level = key === "global" ? st.kill.global : st.kill.venues[key];
  if (!level) return { allowed: false, code: "not_killed", until: null, trigger: null };
  const trigger = st.triggers[key] ?? "operator";
  if (trigger === "R15" || trigger === "R16") return { allowed: false, code: "loss_limit_active", until: nextWibMidnight(now), trigger };
  return { allowed: true, code: null, until: null, trigger };
}

export function actionState(profile: string, now = Date.now()): ActionState | null {
  const st = u3State(profile, now);
  const def = PROFILES.find((p) => p.name === profile);
  if (!st || !def) return null;
  const resume: Record<string, ResumeRule> = { global: resumeRule(st, "global", now) };
  for (const v of def.venues) resume[v.name] = resumeRule(st, v.name, now);
  return { resume, open_positions: 2, open_orders: 1 };
}

export function backtestsOf(profile: string, now = Date.now()): BacktestJob[] {
  const st = u3State(profile, now);
  const def = PROFILES.find((p) => p.name === profile);
  if (!st || !def) return [];
  return st.backtests.map((j) => advance(j, def, now));
}

/** Queued 1 s, then runs BACKTEST_MS with linear progress, then done with a result. */
function advance(j: BacktestJob, def: ProfileDef, now: number): BacktestJob {
  if (j.status === "done" || j.status === "cancelled" || j.status === "failed") return j;
  const t0 = Date.parse(j.created_at);
  const runAt = t0 + 1000;
  if (now < runAt) return j;
  const elapsed = now - runAt;
  if (elapsed >= BACKTEST_MS) return { ...j, status: "done", started_at: iso(runAt), finished_at: iso(runAt + BACKTEST_MS), progress: "1", result: result(def, j.id.length) };
  const pct = Math.floor((elapsed / BACKTEST_MS) * 100) / 100;
  return { ...j, status: "running", started_at: iso(runAt), progress: String(pct) };
}

function audit(st: ProfileState, profile: string, kind: string, code: string, fields: AuditEvent["fields"], venue: string | null = null): { kind: string; id: string } {
  seq += 1;
  const id = `${kind}:u3-${seq}`;
  st.audit = [{ id, at: iso(Date.now()), kind, summary_code: code, actor: MOCK_IDENTITY.login, profile, venue, symbol: null, ref: null, fields }, ...st.audit];
  return { kind, id };
}

const okOut = (action: string, code: string, a: { kind: string; id: string } | null, data: Record<string, unknown> | null = null): ActionOut => ({
  status: 200,
  code: "ok",
  data: { action, code, audit: a, replayed: false, data },
});
const no = (status: number, code: string, details?: Record<string, unknown>): ActionOut => ({ status, code, message: code, details });

const TYPED = new Set(["kill", "panic", "resume", "strategy_resume", "fee_waive"]);
const REASON = new Set(["resume", "strategy_resume", "fee_waive"]);

function routeKind(rest: string): string | null {
  if (rest === "kill") return "kill";
  if (rest === "panic") return "panic";
  if (rest === "resume") return "resume";
  if (/^strategies\/[^/]+\/pause$/.test(rest)) return "strategy_pause";
  if (/^strategies\/[^/]+\/resume$/.test(rest)) return "strategy_resume";
  if (rest === "pipeline/runs") return "pipeline_run";
  if (rest === "backtests") return "backtest_start";
  if (/^backtests\/[^/]+\/cancel$/.test(rest)) return "backtest_cancel";
  if (/^memory\/proposals\/[^/]+\/(accept|reject)$/.test(rest)) return rest.endsWith("accept") ? "memory_accept" : "memory_reject";
  if (/^tx-fees\/[^/]+\/waive$/.test(rest)) return "fee_waive";
  return null;
}

function checks(req: ActionReq, kind: string): ActionOut | null {
  if (req.cookies.taos_act === "off") return no(403, "not_operator");
  if (req.headers["x-taos-action"] !== "1") return no(403, "missing_action_header");
  const origin = req.headers.origin;
  if (origin && req.headers.host && new URL(origin).host !== req.headers.host) return no(403, "origin_mismatch");
  if (typeof req.body.idempotency_key !== "string" || req.body.idempotency_key.length < 8) return no(400, "bad_request");
  if (TYPED.has(kind) && req.body.confirm !== req.profile) return no(400, "confirm_mismatch");
  const reason = typeof req.body.reason === "string" ? req.body.reason.trim() : "";
  if (REASON.has(kind) && reason.length < 3) return no(400, "reason_required");
  if (reason.length > 500) return no(400, "reason_too_long");
  return null;
}

/** One action. Idempotent per key: same key + same body = the first answer, marked replayed. */
export function handleAction(req: ActionReq): ActionOut {
  const kind = routeKind(req.rest);
  if (!kind) return no(404, "not_found");
  const failed = checks(req, kind);
  if (failed) return failed;
  const key = `${req.profile}:${String(req.body.idempotency_key)}`;
  const bodyText = JSON.stringify({ ...req.body, rest: req.rest });
  const seen = idem.get(key);
  if (seen) {
    if (seen.body !== bodyText) return no(409, "idempotency_conflict");
    return seen.out.data ? { ...seen.out, data: { ...seen.out.data, replayed: true } } : seen.out;
  }
  if (req.cookies.taos_act_fault === "timeout" && !faulted.has(key)) {
    faulted.add(key);
    // The daemon did act, the answer was lost: the resend must return this result, not act again.
    const out = act(req, kind);
    if (out.status === 200) idem.set(key, { body: bodyText, out });
    return no(504, "rpc_timeout");
  }
  const out = act(req, kind);
  if (out.status === 200) idem.set(key, { body: bodyText, out });
  return out;
}

function act(req: ActionReq, kind: string): ActionOut {
  const now = Date.now();
  const st = u3State(req.profile, now);
  const def = PROFILES.find((p) => p.name === req.profile);
  if (!st || !def) return no(404, "not_found");
  if (!def.daemonRunning && kind !== "memory_accept" && kind !== "memory_reject" && kind !== "fee_waive" && kind !== "backtest_cancel") return no(503, "daemon_down");
  const reason = typeof req.body.reason === "string" ? req.body.reason.trim() : null;
  switch (kind) {
    case "kill":
    case "panic":
      return killLike(st, req, def, kind, reason);
    case "resume":
      return resume(st, req, def, now, reason);
    case "strategy_pause":
    case "strategy_resume": {
      const name = decodeURIComponent(req.rest.split("/")[1] ?? "");
      if (!def.strategies.includes(name)) return no(404, "strategy_not_found");
      const pausing = kind === "strategy_pause";
      if (pausing === st.paused.has(name)) return no(409, "strategy_state");
      const next = new Set(st.paused);
      if (pausing) next.add(name);
      else next.delete(name);
      st.paused = next;
      const code = pausing ? "strategy_paused" : "strategy_resumed";
      return okOut(kind, code, audit(st, req.profile, "strategy_control", code, { strategy: name, reason }));
    }
    case "pipeline_run": {
      const name = typeof req.body.name === "string" ? req.body.name : "";
      if (!/^[a-z0-9-]{1,64}$/.test(name)) return no(400, "bad_request");
      seq += 1;
      const runId = `run-u3-${seq}`;
      const task = (id: string, key: string, kind: string) => ({ id, key, kind, status: "pending", attempts: 0, max_attempts: 3, error: null });
      st.runs = [{ id: runId, name, trigger: `web:${MOCK_IDENTITY.login}`, status: "pending", created_at: iso(now), counts: { pending: 3 }, tasks: [task("w1", "scan", "market_scan"), task("w2", "brief", "analyst_brief"), task("w3", "final", "synthesis")] }, ...st.runs];
      return okOut(kind, "pipeline_enqueued", audit(st, req.profile, "pipeline_run", "pipeline_run_started", { name, trigger_kind: "web", status: "queued" }), { run_id: runId });
    }
    case "backtest_start":
      return backtestStart(st, req, def, now);
    case "backtest_cancel": {
      const id = decodeURIComponent(req.rest.split("/")[1] ?? "");
      const job = backtestsOf(req.profile, now).find((j) => j.id === id);
      if (!job) return no(404, "not_found");
      if (job.status !== "queued" && job.status !== "running") return no(409, "backtest_finished");
      st.backtests = st.backtests.map((j) => (j.id === id ? { ...job, status: "cancelled", finished_at: iso(now) } : j));
      return okOut(kind, "backtest_cancelled", audit(st, req.profile, "backtest", "backtest_cancelled", { job_id: id }));
    }
    case "memory_accept":
    case "memory_reject": {
      const id = decodeURIComponent(req.rest.split("/")[2] ?? "");
      const prop = st.proposals.find((x) => x.id === id);
      if (!prop) return no(409, "proposal_decided");
      st.proposals = st.proposals.filter((x) => x.id !== id);
      const code = kind === "memory_accept" ? "memory_accepted" : "memory_rejected";
      return okOut(kind, code, audit(st, req.profile, "memory_proposal", code === "memory_accepted" ? "memory_proposal_accepted" : "memory_proposal_rejected", { status: code === "memory_accepted" ? "accepted" : "rejected", entry: prop.entry }));
    }
    case "fee_waive": {
      const id = decodeURIComponent(req.rest.split("/")[1] ?? "");
      const fee = st.fees.find((f) => f.tx_id === id);
      if (!fee) return no(404, "fee_not_found");
      st.fees = st.fees.filter((f) => f.tx_id !== id);
      return okOut(kind, "fee_waived", audit(st, req.profile, "tx_fee_waiver", "tx_fee_waived", { tx_id: id, reason }, fee.venue));
    }
    default:
      return no(404, "not_found");
  }
}

function scopeOf(req: ActionReq, def: ProfileDef): { key: string; venue: string | null } | null {
  if (req.body.scope === "global") return { key: "global", venue: null };
  if (req.body.scope === "venue" && typeof req.body.venue === "string" && def.venues.some((v) => v.name === req.body.venue)) return { key: req.body.venue, venue: req.body.venue };
  return null;
}

function killLike(st: ProfileState, req: ActionReq, def: ProfileDef, kind: "kill" | "panic", reason: string | null): ActionOut {
  const sc = scopeOf(req, def);
  if (!sc) return no(400, "bad_request");
  const level = kind;
  const current = sc.venue ? st.kill.venues[sc.venue] : st.kill.global;
  if (current === level) return okOut(kind, "kill_already_on", null);
  const venues = sc.venue ? { ...st.kill.venues, [sc.venue]: level } : st.kill.venues;
  st.kill = { active: true, global: sc.venue ? st.kill.global : level, venues };
  st.triggers = { ...st.triggers, [sc.key]: "operator" };
  const code = kind === "kill" ? "kill_on" : "panic_on";
  return okOut(kind, code, audit(st, req.profile, "kill_switch", code, { scope: sc.venue ? "venue" : "global", mode: level, action: "on", trigger: "operator", reason }, sc.venue));
}

function resume(st: ProfileState, req: ActionReq, def: ProfileDef, now: number, reason: string | null): ActionOut {
  const sc = scopeOf(req, def);
  if (!sc) return no(400, "bad_request");
  const rule = resumeRule(st, sc.key, now);
  if (!rule.allowed) return no(409, rule.code ?? "resume_not_allowed", { until: rule.until, trigger: rule.trigger });
  const venues = Object.fromEntries(Object.entries(st.kill.venues).filter(([v]) => v !== sc.venue));
  const global = sc.venue ? st.kill.global : null;
  st.kill = { active: global !== null || Object.keys(venues).length > 0, global, venues };
  return okOut("resume", "resumed", audit(st, req.profile, "kill_switch", "kill_off", { scope: sc.venue ? "venue" : "global", mode: "kill", action: "off", trigger: "operator", reason }, sc.venue));
}

function backtestStart(st: ProfileState, req: ActionReq, def: ProfileDef, now: number): ActionOut {
  const { strategy, from, to } = req.body as { strategy?: unknown; from?: unknown; to?: unknown };
  if (typeof strategy !== "string" || !def.strategies.includes(strategy)) return no(404, "strategy_not_found");
  if (typeof from !== "string" || typeof to !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(from) || !/^\d{4}-\d{2}-\d{2}$/.test(to)) return no(400, "backtest_range");
  const days = (Date.parse(to) - Date.parse(from)) / (24 * 60 * MIN);
  if (!(days > 0) || days > BACKTEST_LIMITS.max_days) return no(400, "backtest_range");
  const running = backtestsOf(req.profile, now).filter((j) => j.status === "queued" || j.status === "running").length;
  if (running >= BACKTEST_LIMITS.max_running) return no(409, "backtest_cap");
  seq += 1;
  const id = `bt-u3-${seq}`;
  const tf = typeof req.body.timeframe === "string" ? req.body.timeframe : null;
  const job: BacktestJob = { id, strategy, status: "queued", params: { from, to, symbols: def.symbols.map((x) => x.symbol), timeframe: tf }, created_at: iso(now), started_at: null, finished_at: null, progress: null, actor: MOCK_IDENTITY.login, error_code: null, result: null };
  st.backtests = [job, ...st.backtests];
  return okOut("backtest_start", "backtest_queued", audit(st, req.profile, "backtest", "backtest_queued", { job_id: id, strategy, from, to }), { job_id: id });
}

export const BACKTEST_LIMITS = { max_days: 365, min_from: "2024-01-01", timeframes: ["5m", "15m", "1h", "4h", "1d"], max_running: 1 };

/** Chat: the reply as SSE frames (start, deltas, done). */
export function chatReply(profile: string, text: string, now = Date.now()): { frames: string[]; status: number; code?: string } {
  const st = u3State(profile, now);
  const def = PROFILES.find((p) => p.name === profile);
  if (!st || !def) return { frames: [], status: 404, code: "not_found" };
  if (!def.daemonRunning) return { frames: [], status: 503, code: "daemon_down" };
  if (text.trim().length === 0) return { frames: [], status: 400, code: "bad_request" };
  if (text.length > 4000) return { frames: [], status: 400, code: "message_too_long" };
  seq += 1;
  const mid = `c-${seq}`;
  const rid = `c-${seq}r`;
  const answer = `Diterima: "${text.slice(0, 80)}". Untuk ${profile}: 2 posisi terbuka, kill switch ${st.kill.active ? "AKTIF" : "off"}. Saya hanya bisa mengusulkan; order tetap lewat Risk Engine.`;
  st.chat = [...st.chat, { id: mid, role: "operator", text, at: iso(now), author: MOCK_IDENTITY.login, channel: "web" }, { id: rid, role: "agent", text: answer, at: iso(now + 1500), author: null, channel: "web" }];
  const words = answer.split(/(?<= )/);
  const frames = [`event: start\ndata: ${JSON.stringify({ message_id: mid, reply_id: rid })}\n\n`];
  for (let i = 0; i < words.length; i += 3) frames.push(`event: delta\ndata: ${JSON.stringify({ reply_id: rid, text: words.slice(i, i + 3).join("") })}\n\n`);
  frames.push(`event: done\ndata: ${JSON.stringify({ reply_id: rid, code: "ok" })}\n\n`);
  return { frames, status: 200 };
}
