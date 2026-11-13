/**
 * U3 mock (docs/specs/U3-ui-api.md, shapes from tests/fixtures/ui_api/u3 copied to
 * mock/fixtures/u3): write actions with the server's checks in the server's order over a small
 * in-memory state. All values invented.
 *
 * Cookies: `taos_act=off` -> session cannot act (`not_operator`; `taos_act_reason=<code>` picks
 * another reason); `taos_daemon_ui=off` -> the daemon has no UI socket (`actions.available`
 * false); `taos_act_fault=timeout` -> the first send of every idempotency key acts but answers
 * 503 daemon_unavailable (outcome unknown), so the same-key resend path is testable.
 */
import type { AuditEvent } from "../src/api/typesU2";
import type { ActionResult, ActionsInfo, BacktestDetail, ChatTurn, Identity, MemoryProposal } from "../src/api/typesU3";
import type { KillEvent, KillSwitch, PipelineRun } from "../src/api/types";
import { PROFILES, type ProfileDef } from "./profiles";
import { iso } from "./rand";
import { mockSha } from "./respond";
import { LIMITS_U45, runU45, SPECS_U45 } from "./u45";
import { defWithCreated, hasVersion, pauseU4, statusOf as statusU4, unpauseU4 } from "./u4strategy";
import { backtestQ1, SIG_RANDOM } from "./q1";

export const MOCK_IDENTITY: Identity = { login: "operator@example.com", display_name: "Operator", node: "mock-laptop", node_id: "nMOCK1CNTRL", tags: [], source: "tailscale_whois" };

export interface ActionReq {
  profile: string;
  name: string;
  body: Record<string, unknown>;
  headers: Record<string, string>;
  cookies: Record<string, string>;
}

export interface ActionOut {
  status: number;
  /** 200: the action result; else the error object (`code`, `message`, extras). */
  data?: ActionResult;
  error?: Record<string, unknown>;
}

interface Job extends BacktestDetail {
  /** Mock timing: when the job finishes. */
  doneAt: number;
}

interface ProfileState {
  kill: KillSwitch;
  kills: KillEvent[];
  status: Map<string, string>;
  webPaused: Set<string>;
  audit: AuditEvent[];
  jobs: Job[];
  proposals: MemoryProposal[];
  turns: (ChatTurn & { doneAt: number })[];
  runs: PipelineRun[];
}

const SEC = 1000;
const MIN = 60 * SEC;
const BACKTEST_MS = 6 * SEC;
const CHAT_MS = 2500;
const state = new Map<string, ProfileState>();
const idem = new Map<string, { body: string; out: ActionOut }>();
const faulted = new Set<string>();
let seq = 0;

/** The server schema (taos.webactions.schema.SPECS): body keys, confirm, reason, rate class. */
const SPECS_U3: Record<string, { keys: string[]; confirm?: boolean; reason?: boolean; confirmMode?: boolean; klass: string }> = {
  kill: { keys: ["venue"], confirm: true, klass: "emergency" },
  panic: { keys: ["venue"], confirm: true, klass: "emergency" },
  resume: { keys: ["venue"], confirm: true, reason: true, klass: "emergency" },
  "strategy-pause": { keys: ["strategy"], klass: "control" },
  "strategy-unpause": { keys: ["strategy"], confirm: true, klass: "control" },
  "pipeline-run": { keys: ["pipeline"], klass: "control" },
  backtest: { keys: ["strategy", "mode", "from", "to", "fee_bps", "slippage_bps", "train", "test", "step", "holdout", "grid", "version_id"], klass: "backtest" },
  "backtest-cancel": { keys: ["job_id"], klass: "control" },
  "memory-accept": { keys: ["proposal_id", "check"], klass: "control" },
  "memory-reject": { keys: ["proposal_id"], klass: "control" },
  chat: { keys: ["text"], klass: "chat" },
  "chat-new": { keys: [], klass: "control" },
};
const LIMITS_U3: Record<string, [number, number]> = { emergency: [6, 60], control: [20, 60], chat: [10, 60], backtest: [6, 3600] };
// Merged lazily: u45 -> u4settings/u5 import this module, so at its first evaluation the U45
// tables may not be initialised yet (import cycle); reading them at call time is safe.
const allSpecs = (): typeof SPECS_U3 => ({ ...SPECS_U3, ...SPECS_U45 });
const allLimits = (): typeof LIMITS_U3 => ({ ...LIMITS_U3, ...LIMITS_U45 });

function initial(def: ProfileDef, now: number): ProfileState {
  const s0 = def.strategies[0] ?? "momentum";
  const job: Job = {
    id: `bt-${(def.seed * 1048576).toString(16).padStart(8, "0")}`,
    strategy: s0,
    mode: "walkforward",
    status: "done",
    params: { from: "2026-05-01", to: "2026-11-01", train: "90d", test: "30d" },
    requested_by: MOCK_IDENTITY.login,
    node: MOCK_IDENTITY.node,
    created_at: iso(now - 26 * 60 * MIN),
    started_at: iso(now - 26 * 60 * MIN + SEC),
    finished_at: iso(now - 26 * 60 * MIN + 191 * SEC),
    elapsed_s: 190,
    summary: { net_return_pct: "3.42", max_drawdown_pct: "4.1", sharpe: "1.18", trades: "18", win_rate_pct: "55.6" },
    error: null,
    result: { mode: "walkforward", windows: [], oos: { net_return_pct: "3.42" }, trial: { spec_sha: "3f9a5c0e1b7d2a4c", grid_key: "", configs: 1, kind: "walkforward" }, significance: SIG_RANDOM(7) },
    doneAt: 0,
  };
  return {
    kill: { ...def.kill, venues: { ...def.kill.venues } },
    kills: [],
    status: new Map(),
    webPaused: new Set(),
    audit: [],
    jobs: [job],
    proposals: [
      { id: 4, entry: "Operator prefers no new positions on Friday after 21:00 WIB.", check: "a1b2c3", created_at: iso(now - 50 * MIN) },
      { id: 5, entry: "Operator wants BTC only on weekdays.", check: "0f9e8d", created_at: iso(now - 130 * MIN) },
    ],
    turns: [
      { id: "t-00000001", status: "done", login: MOCK_IDENTITY.login, node: MOCK_IDENTITY.node, prompt: "status singkat?", reply: "Equity naik 0,4% hari ini. 2 posisi terbuka, tidak ada alert kritis.", session_id: "s-0f1e2d3c", created_at: iso(now - 40 * MIN), finished_at: iso(now - 40 * MIN + 9 * SEC), doneAt: 0 },
    ],
    runs: [],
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

const hex = (n: number, w = 16) => n.toString(16).padStart(w, "0");
const nextId = (prefix: string, width = 16) => {
  seq += 1;
  return `${prefix}${hex(seq * 2654435761, width).slice(-width)}`;
};

// ---------- overlays the U1/U2 mock routes apply ----------

export const killOverlay = (p: string): KillSwitch | null => state.get(p)?.kill ?? null;
export const killsOverlay = (p: string): KillEvent[] => state.get(p)?.kills ?? [];
export const auditOverlay = (p: string): AuditEvent[] => state.get(p)?.audit ?? [];
export const runsOverlay = (p: string): PipelineRun[] => state.get(p)?.runs ?? [];
export const statusOverlay = (p: string, name: string): string | null => state.get(p)?.status.get(name) ?? null;

// ---------- reads ----------

export function sessionU3(cookies: Record<string, string>, auth: "tailnet" | "token") {
  if (auth === "token") return { identity: null, can_act: false, act_reason: "token_mode" };
  if (cookies.taos_act === "off") return { identity: MOCK_IDENTITY, can_act: false, act_reason: cookies.taos_act_reason ?? "not_operator" };
  return { identity: MOCK_IDENTITY, can_act: true, act_reason: null };
}

export function actionsInfo(profile: string, cookies: Record<string, string>, auth: "tailnet" | "token"): ActionsInfo {
  const def = PROFILES.find((p) => p.name === profile);
  const s = sessionU3(cookies, auth);
  const ui = cookies.taos_daemon_ui !== "off";
  const running = def?.daemonRunning ?? false;
  const daemonReason = !running ? "daemon_down" : !ui ? "daemon_no_ui_socket" : null;
  const reason = s.act_reason ?? daemonReason;
  return {
    available: reason === null,
    reason,
    identity: s.identity,
    daemon: { ui_socket: running && ui, version: running ? "0.1.0" : null },
    actions: Object.entries(allSpecs()).map(([name, spec]) => ({ name, confirm: !!spec.confirm, reason_required: !!spec.reason, rate_limit: { limit: allLimits()[spec.klass]?.[0] ?? 20, window_s: allLimits()[spec.klass]?.[1] ?? 60 } })),
    chat: reason === null ? { available: true, reason: null } : { available: false, reason },
  };
}

/** Jobs with the mock timing applied (queued 1 s, running, then done with a summary). */
export function backtestsOf(profile: string, now = Date.now()): BacktestDetail[] {
  const st = u3State(profile, now);
  if (!st) return [];
  return st.jobs.map((j) => {
    const { doneAt, ...job } = j;
    if (job.status !== "queued" && job.status !== "running") return job;
    const t0 = Date.parse(job.created_at);
    if (now < t0 + SEC) return job;
    if (now < doneAt) return { ...job, status: "running", started_at: iso(t0 + SEC) };
    return {
      ...job,
      status: "done",
      started_at: iso(t0 + SEC),
      finished_at: iso(doneAt),
      elapsed_s: Math.round((doneAt - t0 - SEC) / SEC),
      summary: { net_return_pct: seq % 2 ? "-1.82" : "6.41", max_drawdown_pct: "3.95", sharpe: "1.27", trades: "42", win_rate_pct: "54.8" },
      result: { mode: job.mode, metrics: { net_return_pct: seq % 2 ? "-1.82" : "6.41" }, ...backtestQ1(job.mode, seq % 2 === 1) },
    };
  });
}

export const jobItem = (j: BacktestDetail) => Object.fromEntries(Object.entries(j).filter(([k]) => k !== "result"));

export function chatTurnsOf(profile: string, now = Date.now()): ChatTurn[] {
  const st = u3State(profile, now);
  if (!st) return [];
  return st.turns.map(({ doneAt, ...t }) => (t.status === "pending" && now >= doneAt ? { ...t, status: "done", reply: replyFor(profile, t.prompt, st), finished_at: iso(doneAt) } : t)).reverse();
}

function replyFor(profile: string, prompt: string, st: ProfileState): string {
  return `Diterima: "${prompt.slice(0, 80)}". Untuk ${profile}: 2 posisi terbuka, kill switch ${st.kill.active ? "AKTIF" : "off"}. Saya hanya bisa mengusulkan; order tetap lewat Risk Engine.`;
}

// ---------- actions ----------

export const err = (status: number, code: string, extra: Record<string, unknown> = {}): ActionOut => ({ status, error: { code, message: code, ...extra } });

function audit(st: ProfileState, req: ActionReq, actionId: string, summary: string, resultCode: string | null, venue: string | null = null): void {
  st.audit = [
    {
      id: `web_action:${actionId}`,
      at: iso(Date.now()),
      kind: "web_action",
      summary_code: summary,
      actor: `web:${MOCK_IDENTITY.login}`,
      profile: req.profile,
      venue,
      symbol: null,
      ref: { type: "ui_action", id: actionId },
      fields: { action: req.name, result_code: resultCode, login: MOCK_IDENTITY.login, node: MOCK_IDENTITY.node, node_id: MOCK_IDENTITY.node_id, peer: "100.64.0.7", detail: null },
    },
    ...st.audit,
  ];
}

/** Steps 3-4: same origin (when the client sends Origin) and the action header. */
export function preChecks(headers: Record<string, string>): ActionOut | null {
  const origin = headers.origin;
  if (origin && headers.host && new URL(origin).host !== headers.host) return err(403, "forbidden");
  if (headers["sec-fetch-site"] && headers["sec-fetch-site"] !== "same-origin") return err(403, "forbidden");
  if (headers["x-taos-action"] !== "1") return err(403, "missing_action_header");
  return null;
}

/** Steps 3-8 of the contract (the U1 host/profile checks ran in the handler). */
function checks(req: ActionReq, auth: "tailnet" | "token"): ActionOut | null {
  if (auth === "token") return err(403, "token_mode");
  const pre = preChecks(req.headers);
  if (pre) return pre;
  const spec = allSpecs()[req.name];
  if (!spec) return err(404, "not_found");
  const s = sessionU3(req.cookies, auth);
  if (!s.can_act) return err(403, s.act_reason ?? "not_operator");
  const allowed = new Set(["idempotency_key", ...spec.keys, ...(spec.confirm ? ["confirm"] : []), ...(spec.reason ? ["reason"] : []), ...(spec.confirmMode ? ["confirm_mode"] : [])]);
  if (Object.keys(req.body).some((k) => !allowed.has(k))) return err(400, "bad_request");
  const key = req.body.idempotency_key;
  if (typeof key !== "string" || !/^[A-Za-z0-9_-]{16,64}$/.test(key)) return err(400, "bad_request");
  if (spec.confirm && req.body.confirm !== req.profile) return err(400, "confirm_mismatch");
  if (spec.confirmMode && (typeof req.body.confirm_mode !== "string" || (req.name === "promote" && req.body.confirm_mode !== req.body.target))) return err(400, "confirm_mismatch");
  if (spec.reason) {
    const r = req.body.reason;
    if (typeof r !== "string" || !r.trim() || r.length > 500) return err(400, "reason_required");
  }
  if (req.name === "backtest" && req.body.mode === "sweep") return err(400, "mode_not_allowed");
  return null;
}

export function handleAction(req: ActionReq, auth: "tailnet" | "token"): ActionOut {
  const failed = checks(req, auth);
  if (failed) {
    const st = u3State(req.profile);
    if (st && failed.status !== 404 && auth === "tailnet") audit(st, req, nextId("a-"), "web_action_refused", String(failed.error?.code ?? ""));
    return failed;
  }
  const def = PROFILES.find((p) => p.name === req.profile);
  if (!def?.daemonRunning) return err(503, "daemon_unavailable");
  if (req.cookies.taos_daemon_ui === "off") return err(503, "daemon_no_ui_socket");
  const key = `${req.profile}:${String(req.body.idempotency_key)}`;
  // Like the server's HMAC: a secret value never sits in the idempotency store as text.
  const params = Object.fromEntries(Object.entries(req.body).filter(([k]) => k !== "idempotency_key").map(([k, v]) => [k, k === "value" && typeof v === "string" ? mockSha(v) : v]));
  const bodyText = JSON.stringify({ name: req.name, params });
  const seen = idem.get(key);
  if (seen) {
    if (seen.body !== bodyText) return err(409, "idempotency_conflict", { action_id: seen.out.data?.action_id ?? seen.out.error?.action_id });
    return seen.out.data ? { ...seen.out, data: { ...seen.out.data, replayed: true } } : seen.out;
  }
  const out = act(req, def);
  idem.set(key, { body: bodyText, out });
  if (req.cookies.taos_act_fault === "timeout" && !faulted.has(key)) {
    // The daemon did act; the answer was lost. The resend must get this result, not act again.
    faulted.add(key);
    return err(503, "daemon_unavailable");
  }
  return out;
}

function act(req: ActionReq, def: ProfileDef): ActionOut {
  const st = u3State(req.profile) as ProfileState;
  const actionId = nextId("a-");
  const out = run(st, req, def, actionId);
  if (out.status === 200 && out.data) audit(st, req, actionId, "web_action_done", out.data.result_code, typeof req.body.venue === "string" ? req.body.venue : null);
  else audit(st, req, actionId, "web_action_refused", String(out.error?.result_code ?? out.error?.code ?? ""));
  return out;
}

export const done = (actionId: string, resultCode: string, result: Record<string, unknown>, status: "done" | "accepted" = "done"): ActionOut => ({ status: 200, data: { action_id: actionId, status, result_code: resultCode, replayed: false, result } });
export const refused = (actionId: string, resultCode: string): ActionOut => err(409, "refused", { action_id: actionId, result_code: resultCode });

function run(st: ProfileState, req: ActionReq, def: ProfileDef, id: string): ActionOut {
  const b = req.body;
  switch (req.name) {
    case "kill":
    case "panic":
      return killLike(st, def, id, req.name, typeof b.venue === "string" ? b.venue : null);
    case "resume":
      return resume(st, def, id, typeof b.venue === "string" ? b.venue : null);
    case "strategy-pause":
    case "strategy-unpause":
      return strategy(st, def, id, req.name, String(b.strategy ?? ""));
    case "pipeline-run": {
      const name = String(b.pipeline ?? "");
      if (name !== "scan-brief") return refused(id, "unknown_pipeline");
      const now = Date.now();
      if (st.runs.some((r) => r.name === name && now - Date.parse(r.created_at) < 10 * SEC)) return refused(id, "pipeline_running");
      const runId = nextId("p-", 8);
      const task = (tid: string, key: string, kind: string) => ({ id: tid, key, kind, status: "pending", attempts: 0, max_attempts: 3, error: null });
      st.runs = [{ id: runId, name, trigger: `web:${id}`, status: "pending", created_at: iso(now), counts: { pending: 3 }, tasks: [task("w1", "scan", "market_scan"), task("w2", "brief", "analyst_brief"), task("w3", "final", "synthesis")] }, ...st.runs];
      return done(id, "queued", { run_id: runId }, "accepted");
    }
    case "backtest":
      return backtest(st, def, id, req);
    case "backtest-cancel": {
      const job = backtestsOf(req.profile).find((j) => j.id === b.job_id);
      if (!job || (job.status !== "queued" && job.status !== "running")) return done(id, "not_running", {});
      st.jobs = st.jobs.map((j) => (j.id === job.id ? { ...j, status: "cancelled", finished_at: iso(Date.now()), started_at: job.started_at } : j));
      return done(id, "cancelled", {});
    }
    case "memory-accept":
    case "memory-reject": {
      const p = st.proposals.find((x) => x.id === b.proposal_id);
      if (!p) return refused(id, "proposal_not_pending");
      if (req.name === "memory-accept" && b.check !== p.check) return refused(id, "check_mismatch");
      st.proposals = st.proposals.filter((x) => x.id !== p.id);
      return done(id, req.name === "memory-accept" ? "accepted" : "rejected", { proposal_id: p.id });
    }
    case "chat": {
      const text = typeof b.text === "string" ? b.text : "";
      if (!text.trim() || text.length > 4000) return err(400, "bad_request");
      const now = Date.now();
      const turnId = nextId("t-", 8);
      st.turns = [...st.turns, { id: turnId, status: "pending", login: MOCK_IDENTITY.login, node: MOCK_IDENTITY.node, prompt: text, reply: null, session_id: "s-0f1e2d3c", created_at: iso(now), finished_at: null, doneAt: now + CHAT_MS }];
      return done(id, "queued", { turn_id: turnId }, "accepted");
    }
    case "chat-new":
      return done(id, "reset", {});
    default:
      return runU45(req, def, id) ?? err(404, "not_found");
  }
}

function killLike(st: ProfileState, def: ProfileDef, id: string, level: "kill" | "panic", venue: string | null): ActionOut {
  if (venue !== null && !def.venues.some((v) => v.name === venue)) return refused(id, "unknown_venue");
  st.kill = venue === null ? { ...st.kill, active: true, global: level } : { ...st.kill, active: true, venues: { ...st.kill.venues, [venue]: level } };
  st.kills = [{ id: nextId("k-", 8), scope: venue === null ? "global" : "venue", venue, mode: level, action: "on", trigger: `web:${id}`, actor: `operator:web:${MOCK_IDENTITY.login}`, at: iso(Date.now()) }, ...st.kills];
  const scope = venue === null ? "global" : "venue";
  if (level === "kill") return done(id, "kill_on", { scope, venue, cancelled: 1 });
  // A live_micro perp venue in the mock cannot close everything: shows the loud "remaining" line.
  const remaining = def.mode === "live_micro" ? 1 : 0;
  return done(id, "panic_on", { scope, venue, cancelled: 1, closed: 2 - remaining, remaining_positions: remaining });
}

function resume(st: ProfileState, def: ProfileDef, id: string, venue: string | null): ActionOut {
  if (venue !== null && !def.venues.some((v) => v.name === venue) && !(venue in st.kill.venues)) return refused(id, "unknown_venue");
  const previous = { global: st.kill.global, venues: { ...st.kill.venues } };
  const cleared = venue === null ? [...(st.kill.global ? ["global"] : []), ...Object.keys(st.kill.venues)] : venue in st.kill.venues ? [venue] : [];
  if (cleared.length === 0) return done(id, "nothing_to_resume", { scope: venue === null ? "global" : "venue", venue, previous, loss_limit_trip: false, still_active: previous });
  // The initial venue kills of the mock profiles were set by R15 (loss limit).
  const lossTrip = cleared.some((c) => c !== "global" && c in def.kill.venues && !st.kills.some((k) => k.venue === c && k.action === "on"));
  const venues = venue === null ? {} : Object.fromEntries(Object.entries(st.kill.venues).filter(([v]) => v !== venue));
  const global = venue === null ? null : st.kill.global;
  st.kill = { active: global !== null || Object.keys(venues).length > 0, global, venues };
  st.kills = [{ id: nextId("k-", 8), scope: venue === null ? "global" : "venue", venue, mode: "kill", action: "off", trigger: `web:${id}`, actor: `operator:web:${MOCK_IDENTITY.login}`, at: iso(Date.now()) }, ...st.kills];
  return done(id, "resumed", { scope: venue === null ? "global" : "venue", venue, previous, loss_limit_trip: lossTrip, still_active: { global, venues } });
}

function strategy(st: ProfileState, def: ProfileDef, id: string, name: string, s: string): ActionOut {
  if (!def.strategies.includes(s)) return err(400, "bad_request");
  // The U4b mock owns the file (status line + sha256); U3 keeps its own pause bookkeeping.
  const current = statusU4(def.name, s) ?? st.status.get(s) ?? (s === "mean-revert" ? "draft" : "active");
  if (name === "strategy-pause") {
    if (current !== "active") return refused(id, "not_active");
    const sha = pauseU4(def.name, s);
    st.status = new Map(st.status).set(s, "watch");
    st.webPaused = new Set(st.webPaused).add(s);
    return done(id, "paused", { strategy: s, status_before: "active", status_after: "watch", sha256: sha });
  }
  if (current !== "watch" || !st.webPaused.has(s)) return refused(id, "not_paused");
  const un = unpauseU4(def.name, s);
  if (un.code) return refused(id, un.code);
  st.status = new Map(st.status).set(s, "active");
  st.webPaused = new Set([...st.webPaused].filter((x) => x !== s));
  return done(id, "unpaused", { strategy: s, status_before: "watch", status_after: "active", sha256: un.sha });
}

function backtest(st: ProfileState, def: ProfileDef, id: string, req: ActionReq): ActionOut {
  const b = req.body;
  const day = /^\d{4}-\d{2}-\d{2}$/;
  if (typeof b.strategy !== "string" || !defWithCreated(def).strategies.includes(b.strategy)) return err(400, "bad_request");
  if ((b.mode !== "run" && b.mode !== "walkforward") || typeof b.from !== "string" || typeof b.to !== "string" || !day.test(b.from) || !day.test(b.to) || b.from >= b.to) return err(400, "bad_request");
  if (b.mode === "walkforward" && (typeof b.train !== "string" || typeof b.test !== "string")) return err(400, "bad_request");
  if (b.version_id !== undefined && (typeof b.version_id !== "number" || !Number.isInteger(b.version_id))) return err(400, "bad_request");
  if (typeof b.version_id === "number" && !hasVersion(def.name, b.strategy, b.version_id)) return refused(id, "unknown_version");
  if (backtestsOf(req.profile).some((j) => j.status === "queued" || j.status === "running")) return refused(id, "job_running");
  const now = Date.now();
  const jobId = nextId("bt-", 8);
  const params = Object.fromEntries(Object.entries(b).filter(([k]) => !["idempotency_key", "strategy", "mode"].includes(k)));
  st.jobs = [{ id: jobId, strategy: b.strategy, mode: b.mode, status: "queued", params, requested_by: MOCK_IDENTITY.login, node: MOCK_IDENTITY.node, created_at: iso(now), started_at: null, finished_at: null, elapsed_s: null, summary: null, error: null, result: null, doneAt: now + SEC + BACKTEST_MS }, ...st.jobs];
  return done(id, "queued", { job_id: jobId }, "accepted");
}
