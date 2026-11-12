/**
 * The mock API, framework-free: one function from request to response. Used by the Vite
 * dev/preview middleware (Playwright, screenshots, `pnpm dev:mock`) and by MSW in unit tests.
 *
 * Scenario (cookie `taos_mock`): normal | empty | error | busy | forbidden. `busy` refuses the
 * stream with 503 stream_busy so the UI falls back to polling; `forbidden` answers 403 like a
 * device that is not on the tailnet.
 * Auth mode (cookie `taos_auth`): tailnet (default; no login, every profile visible) | token.
 */
import { buildCandles, buildOverview, buildProfile, type ProfileData } from "./generate";
import { MOCK_TOKEN, MOCK_TOKEN_SINGLE, PROFILES } from "./profiles";
import { actionState, auditOverlay, runsOverlay, BACKTEST_LIMITS, backtestsOf, chatReply, handleAction, killOverlay, MOCK_IDENTITY, resetU3, u3State } from "./u3";
import { agentMemory, agentSessions, audit, AUDIT_KINDS, events, logHead, logMatches, logPage, logTail, pipelineRun, type LogQuery, research, strategyDetail, strategyErrors } from "./u2";

export interface MockRequest {
  method: string;
  url: string;
  cookie?: string | null;
  body?: string | null;
  contentType?: string | null;
  /** Lower-case header names (U3 action checks). */
  headers?: Record<string, string>;
}

export interface MockResponse {
  status: number;
  headers: Record<string, string>;
  body: unknown;
}

export type Scenario = "normal" | "empty" | "error" | "busy" | "forbidden";
export type AuthMode = "tailnet" | "token";
export const MOCK_PEER = "100.64.0.7";

const SESSION_COOKIE = "taos_dash";
const sessions = new Map<string, Set<string>>();
let failures = 0;
const LOCKOUT_AFTER = 10;

const startedAt = Math.floor(Date.now() / 60_000) * 60_000;
const store = new Map<string, ProfileData>(PROFILES.map((p) => [p.name, buildProfile(p, startedAt)]));

export function resetMock(): void {
  sessions.clear();
  failures = 0;
  resetU3();
}

/** Overview with the U3 kill state laid over the static profile definition. */
function withKill<T extends { kill_switch: unknown; profile: string }>(ov: T): T {
  const k = killOverlay(ov.profile);
  return k ? { ...ov, kill_switch: k } : ov;
}

function cookies(raw: string | null | undefined): Record<string, string> {
  const out: Record<string, string> = {};
  for (const part of (raw ?? "").split(";")) {
    const [k, ...v] = part.trim().split("=");
    if (k) out[k] = decodeURIComponent(v.join("="));
  }
  return out;
}

const meta = (extra: Record<string, unknown> = {}) => ({ api_version: "1", server_time: new Date().toISOString().replace(/\.\d{3}Z$/, "Z"), ...extra });
const ok = (data: unknown, extra: Record<string, unknown> = {}, headers: Record<string, string> = {}): MockResponse => ({
  status: 200,
  headers: { "Content-Type": "application/json; charset=utf-8", ...headers },
  body: { ok: true, data, meta: meta(extra) },
});
const fail = (status: number, code: string, message: string, headers: Record<string, string> = {}): MockResponse => ({
  status,
  headers: { "Content-Type": "application/json; charset=utf-8", ...headers },
  body: { ok: false, error: { code, message } },
});

function decodeCursor(cursor: string | null): number {
  if (!cursor) return 0;
  try {
    return Number.parseInt(atob(cursor), 10);
  } catch {
    return Number.NaN;
  }
}

/** Keyset-like pagination over an in-memory list; the cursor is an opaque offset. */
function page<T>(items: readonly T[], q: URLSearchParams, extra: Record<string, unknown> = {}): MockResponse {
  const limit = q.has("limit") ? Number(q.get("limit")) : 50;
  if (!Number.isInteger(limit) || limit < 1 || limit > 200) return fail(400, "bad_request", "limit must be an integer 1..200");
  const cursor = q.get("cursor");
  const offset = decodeCursor(cursor);
  if (cursor && (!Number.isFinite(offset) || offset > items.length)) return fail(400, "bad_cursor", "cursor does not match this list");
  const slice = items.slice(offset, offset + limit);
  const next = offset + limit < items.length ? btoa(String(offset + limit)) : null;
  return ok(slice, { limit, next_cursor: next, ...extra });
}

export function scenarioOf(req: MockRequest): Scenario {
  const v = cookies(req.cookie).taos_mock;
  return v === "empty" || v === "error" || v === "busy" || v === "forbidden" ? v : "normal";
}

export function authModeOf(req: MockRequest): AuthMode {
  return cookies(req.cookie).taos_auth === "token" ? "token" : "tailnet";
}

export function sessionProfiles(req: MockRequest): Set<string> | null {
  if (authModeOf(req) === "tailnet") return new Set(PROFILES.map((p) => p.name));
  const sid = cookies(req.cookie)[SESSION_COOKIE];
  return sid ? (sessions.get(sid) ?? null) : null;
}

function login(req: MockRequest): MockResponse {
  if (authModeOf(req) === "tailnet") return fail(409, "login_not_used", "login is not used in tailnet mode");
  if (failures >= LOCKOUT_AFTER) return fail(429, "rate_limited", "too many failed attempts", { "Retry-After": "300" });
  if (!(req.contentType ?? "").includes("application/json")) return fail(415, "unsupported_media_type", "expected application/json");
  let token: unknown;
  try {
    token = (JSON.parse(req.body ?? "") as { token?: unknown }).token;
  } catch {
    return fail(400, "bad_request", "body is not JSON");
  }
  if (typeof token !== "string") return fail(400, "bad_request", "token must be a string");
  const granted = token === MOCK_TOKEN ? PROFILES.map((p) => p.name) : token === MOCK_TOKEN_SINGLE ? ["demo"] : null;
  if (!granted) {
    failures += 1;
    return fail(401, "unauthorized", "unauthorized", { "WWW-Authenticate": 'Bearer realm="taos"' });
  }
  failures = 0;
  const existing = sessionProfiles(req) ?? new Set<string>();
  const merged = new Set([...existing, ...granted]);
  const sid = `mock-${Math.random().toString(36).slice(2)}`;
  sessions.set(sid, merged);
  const visible = PROFILES.map((p) => p.name).filter((n) => merged.has(n));
  return ok({ profiles: visible }, {}, { "Set-Cookie": `${SESSION_COOKIE}=${sid}; HttpOnly; SameSite=Strict; Path=/` });
}

export function wobble(): number {
  return Math.floor(Date.now() / 3000);
}

function profileRoute(name: string, rest: string, q: URLSearchParams, scenario: Scenario): MockResponse {
  const data = store.get(name);
  if (!data) return fail(404, "not_found", "not found");
  const empty = scenario === "empty";
  const now = Date.now();
  if (scenario === "error" && rest !== "overview") return fail(503, "unavailable", "journal is locked by a migration");
  switch (rest) {
    case "overview": {
      const ov = withKill(buildOverview(data, now, wobble()));
      return ok(empty ? { ...ov, counts: { open_positions: 0, open_orders: 0, strategies: 0 }, alerts: [] } : ov);
    }
    case "equity":
      return ok({ range: q.get("range") ?? "7d", points: empty ? [] : data.equity, source_points: empty ? 0 : data.equity.length, downsampled: false });
    case "positions":
      return page(empty ? [] : data.positions, q);
    case "orders":
      return page(empty ? [] : data.orders, q);
    case "trades": {
      const state = q.get("state") ?? "closed";
      const open = data.positions.map((p, i) => ({ id: `t-open-${i}`, venue: p.venue, symbol: p.symbol, strategy: p.strategy, side: p.side, qty: p.qty, entry_price: p.avg_entry, exit_price: null, opened_at: p.opened_at, closed_at: null, realized_pnl: null, fees: [] }));
      const all = state === "open" ? open : state === "all" ? [...open, ...data.trades] : data.trades;
      const sym = q.get("symbol");
      const strat = q.get("strategy");
      const items = all.filter((t) => (!sym || t.symbol === sym) && (!strat || t.strategy === strat));
      return page(empty ? [] : items, q);
    }
    case "fills":
      return page(empty ? [] : data.fills.filter((f) => !q.get("symbol") || f.symbol === q.get("symbol")), q);
    case "decisions": {
      const outcome = q.get("outcome") ?? "all";
      const strat = q.get("strategy");
      return page(empty ? [] : data.decisions.filter((d) => (outcome === "all" || d.outcome === outcome) && (!strat || d.strategy === strat)), q);
    }
    case "strategies":
      return page(empty ? [] : data.strategies, q, { load_errors: empty ? 0 : strategyErrors(data.def).length });
    case "signals": {
      const strat = q.get("strategy");
      return page(empty ? [] : data.signals.filter((x) => !strat || x.strategy === strat), q);
    }
    case "jobs":
      return empty ? fail(503, "unavailable", "state.db does not exist yet") : page(data.jobs, q);
    case "pipeline":
      return ok(empty ? { available: false, note: "board not created yet", runs: [], breakers: [], proposal: null } : { ...data.pipeline, runs: [...runsOverlay(name), ...data.pipeline.runs].slice(0, 10) }, { limit: 10, next_cursor: null });
    case "llm-costs":
      return ok(empty ? { ...data.llm, total_usd: "0", calls: 0, by_day: [], by_model: [], by_task: [] } : data.llm);
    case "kill-switch":
      return page(empty ? [] : data.kills, q);
    case "risk":
      return ok(data.risk);
    case "candles": {
      if (!data.def.daemonRunning) return fail(503, "unavailable", "daemon is not running");
      const symbol = q.get("symbol");
      const tf = q.get("timeframe");
      if (!symbol || !tf) return fail(400, "bad_request", "symbol and timeframe are required");
      const known = new Set([...Object.values(data.risk.allowlist).flat(), ...data.strategies.flatMap((st) => st.symbols)]);
      if (!known.has(symbol)) return fail(400, "bad_request", "symbol is not in the allowlist or a strategy");
      const series = buildCandles(data, symbol, tf, Number(q.get("limit") ?? 200), now);
      return ok(empty ? { ...series, candles: [], markers: [] } : series);
    }
    case "logs":
      return logsRoute(data, q, empty, now);
    case "audit": {
      const kind = q.get("kind");
      if (kind && !AUDIT_KINDS.includes(kind)) return fail(400, "bad_request", "unknown kind");
      const rows = [...auditOverlay(name), ...audit(data.def, startedAt)];
      return page(empty ? [] : rows.filter((e) => !kind || e.kind === kind), q, { kinds: AUDIT_KINDS, state_available: !empty });
    }
    case "strategy-errors": {
      const errs = empty ? [] : strategyErrors(data.def);
      return ok(errs, { limit: Math.max(errs.length, 1), next_cursor: null });
    }
    case "events": {
      if (empty) return fail(503, "unavailable", "state.db does not exist yet");
      const strat = q.get("strategy");
      const sym = q.get("symbol");
      return page(events(data.def, startedAt).filter((e) => (!strat || e.strategy === strat) && (!sym || e.symbol === sym)), q);
    }
    case "research":
      return ok(empty ? { channels: [], budget: { max_calls: 20, window_minutes: 15, web_search: false }, state_available: false, event_feeds: [] } : research(data.def, startedAt));
    default:
      return u3Read(name, rest, q, empty);
  }
}

const LOG_LEVELS = ["debug", "info", "warning", "error", "critical"];

function logsRoute(data: ProfileData, q: URLSearchParams, empty: boolean, now: number): MockResponse {
  const limit = q.has("limit") ? Number(q.get("limit")) : 100;
  if (!Number.isInteger(limit) || limit < 1 || limit > 200) return fail(400, "bad_request", "limit must be an integer 1..200");
  const level = q.get("level");
  const source = q.get("source");
  const text = q.get("q");
  if (level && !LOG_LEVELS.includes(level)) return fail(400, "bad_request", "level must be debug|info|warning|error|critical");
  if (source && !/^[a-z0-9_.]{1,64}$/.test(source)) return fail(400, "bad_request", "bad source");
  const base = { source: "file", file: "taos.log", cursor_expired: false };
  if (empty) return ok([], { limit, next_cursor: null, available: false, scanned_bytes: 0, scan_limited: false, ...base });
  const r = logPage(data.def, startedAt, now, q.get("cursor"), limit, { level, source, q: text });
  return ok(r.lines, { limit, next_cursor: r.next, available: true, scanned_bytes: r.lines.length * 180, scan_limited: r.scanLimited, ...base });
}

/** Routes with more than one path segment after the profile. */
function nestedRoute(name: string, rest: string, q: URLSearchParams, scenario: Scenario): MockResponse {
  const data = store.get(name);
  if (!data) return fail(404, "not_found", "not found");
  const empty = scenario === "empty";
  if (scenario === "error") return fail(503, "unavailable", "journal is locked by a migration");
  const strategy = /^strategies\/([^/]+)$/.exec(rest);
  if (strategy?.[1]) {
    const detail = strategyDetail(data.def, decodeURIComponent(strategy[1]), startedAt);
    return detail ? ok(detail) : fail(404, "not_found", "not found");
  }
  const run = /^pipeline\/runs\/([^/]+)$/.exec(rest);
  if (run?.[1]) {
    if (empty) return fail(503, "unavailable", "state.db does not exist yet");
    const found = [...runsOverlay(name), ...data.pipeline.runs].find((r) => r.id === decodeURIComponent(run[1] as string));
    return found ? ok(pipelineRun(found)) : fail(404, "not_found", "not found");
  }
  if (rest === "agent/sessions") {
    if (empty) return fail(503, "unavailable", "state.db does not exist yet");
    const origin = q.get("origin");
    return page(agentSessions(data.def, startedAt).filter((x) => !origin || x.origin === origin), q);
  }
  if (rest === "agent/memory") {
    if (empty) return ok({ agent_notes: { entries: [], updated_at: null, truncated: false }, operator_profile: { entries: [], updated_at: null, truncated: false }, proposals: { pending: 0 }, last_review: null });
    const mem = agentMemory(startedAt);
    return ok({ ...mem, proposals: { pending: u3State(name)?.proposals.length ?? 0 } });
  }
  return u3Read(name, rest, q, empty);
}

/** U3 reads that support the actions. */
function u3Read(name: string, rest: string, q: URLSearchParams, empty: boolean): MockResponse {
  const st = u3State(name);
  if (!st) return fail(404, "not_found", "not found");
  if (rest === "actions/state") {
    const a = actionState(name);
    return a ? ok({ ...a, paused_strategies: [...st.paused] }) : fail(404, "not_found", "not found");
  }
  if (rest === "backtests/limits") return ok(BACKTEST_LIMITS);
  if (rest === "backtests") {
    const strat = q.get("strategy");
    return page(empty ? [] : backtestsOf(name).filter((j) => !strat || j.strategy === strat), q);
  }
  const bt = /^backtests\/([^/]+)$/.exec(rest);
  if (bt?.[1]) {
    const job = backtestsOf(name).find((j) => j.id === decodeURIComponent(bt[1] as string));
    return job ? ok(job) : fail(404, "not_found", "not found");
  }
  if (rest === "agent/memory/proposals") return ok(empty ? [] : st.proposals, { limit: 100, next_cursor: null });
  if (rest === "tx-fees/unwaived") return ok(empty ? [] : st.fees, { limit: 100, next_cursor: null });
  if (rest === "agent/chat") return page(empty ? [] : [...st.chat].reverse(), q);
  if (rest === "agent/chat/state") {
    const def = PROFILES.find((p) => p.name === name);
    return ok({ busy: false, budget: { spent_today_usd: "0.42", budget_today_usd: "5.00", exhausted: false }, daemon_running: def?.daemonRunning ?? false });
  }
  return fail(404, "not_found", "not found");
}

export function handleMock(req: MockRequest): MockResponse {
  const url = new URL(req.url, "http://mock.local");
  const path = url.pathname.replace(/^\/api\/v1/, "");
  const q = url.searchParams;
  // Mock only (never in the real API): e2e tests reset the in-memory action state between tests.
  if (path === "/__mock/reset" && req.method === "POST") {
    resetMock();
    return ok({ reset: true });
  }
  if (path === "/login") {
    return req.method === "POST" ? login(req) : fail(405, "method_not_allowed", "method not allowed", { Allow: "POST" });
  }
  if (path === "/logout") {
    if (!(req.contentType ?? "").includes("application/json")) return fail(415, "unsupported_media_type", "expected application/json");
    const sid = cookies(req.cookie)[SESSION_COOKIE];
    if (sid) sessions.delete(sid);
    return ok({ logged_out: true }, {}, { "Set-Cookie": `${SESSION_COOKIE}=; Max-Age=0; Path=/` });
  }
  if (scenarioOf(req) === "forbidden") return fail(403, "forbidden", `peer 192.0.2.44 is not on the tailnet`);
  const visible = sessionProfiles(req);
  if (!visible) return fail(401, "unauthorized", "unauthorized", { "WWW-Authenticate": 'Bearer realm="taos"' });
  const names = PROFILES.map((p) => p.name).filter((n) => visible.has(n));
  if (path === "/session") {
    const auth = authModeOf(req);
    const actOff = cookies(req.cookie).taos_act === "off";
    const canAct = auth === "tailnet" && !actOff;
    return ok({
      identity: auth === "tailnet" ? MOCK_IDENTITY : null,
      can_act: canAct,
      can_act_code: canAct ? null : auth === "token" ? "token_mode" : "not_operator",
      auth,
      login_required: auth === "token",
      peer: MOCK_PEER,
      profiles: names,
      server_version: "0.9.0-mock",
      api_version: "1",
      server_time: meta().server_time,
      tls: false,
      tls_status: null,
      stream: { interval_s: 3, heartbeat_s: 15, max_duration_s: 900 },
      poll_interval_s: 10,
    });
  }
  if (path === "/profiles") {
    return ok(
      PROFILES.filter((p) => visible.has(p.name)).map((p) => ({ name: p.name, mode: p.mode, base_currency: p.base, venues: p.venues.map((v) => v.name), available: true, error: null })),
      { limit: 50, next_cursor: null },
    );
  }
  const act = /^\/profiles\/([^/]+)\/actions\/(.+)$/.exec(path);
  if (act?.[1] && act[2] && req.method === "POST") {
    const name = decodeURIComponent(act[1]);
    if (!visible.has(name)) return fail(404, "not_found", "not found");
    return actionRoute(req, name, act[2]);
  }
  const nm = /^\/profiles\/([^/]+)\/([a-z-]+\/.+)$/.exec(path);
  if (nm?.[1] && nm[2]) {
    const name = decodeURIComponent(nm[1]);
    if (!visible.has(name)) return fail(404, "not_found", "not found");
    return nestedRoute(name, nm[2], q, scenarioOf(req));
  }
  const m = /^\/profiles\/([^/]+)\/([a-z-]+)$/.exec(path);
  if (m?.[1] && m[2]) {
    const name = decodeURIComponent(m[1]);
    if (!visible.has(name)) return fail(404, "not_found", "not found");
    return profileRoute(name, m[2], q, scenarioOf(req));
  }
  return fail(404, "not_found", "not found");
}

function actionRoute(req: MockRequest, profile: string, rest: string): MockResponse {
  if (!(req.contentType ?? "").includes("application/json")) return fail(415, "unsupported_media_type", "expected application/json");
  let body: Record<string, unknown>;
  try {
    const parsed = JSON.parse(req.body ?? "") as unknown;
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) return fail(400, "bad_request", "body must be a JSON object");
    body = parsed as Record<string, unknown>;
  } catch {
    return fail(400, "bad_request", "body is not JSON");
  }
  const out = handleAction({ profile, rest, body, headers: req.headers ?? {}, cookies: cookies(req.cookie) });
  if (out.status === 200 && out.data) return ok(out.data);
  return { status: out.status, headers: { "Content-Type": "application/json; charset=utf-8" }, body: { ok: false, error: { code: out.code, message: out.message ?? out.code, ...(out.details ? { details: out.details } : {}) } } };
}

export const CHAT_PATH = /^\/api\/v1\/profiles\/([^/]+)\/actions\/chat$/;

/**
 * POST .../actions/chat: same checks as every action, then the reply as SSE frames (the dev
 * server and MSW write them with small delays so the UI really streams).
 */
export function chatRoute(req: MockRequest): { error: MockResponse } | { frames: string[] } {
  const path = new URL(req.url, "http://mock.local").pathname;
  const m = CHAT_PATH.exec(path);
  const visible = sessionProfiles(req);
  if (!visible) return { error: fail(401, "unauthorized", "unauthorized") };
  const profile = decodeURIComponent(m?.[1] ?? "");
  if (!m || !visible.has(profile)) return { error: fail(404, "not_found", "not found") };
  const c = cookies(req.cookie);
  if (c.taos_act === "off") return { error: fail(403, "not_operator", "not an operator") };
  if ((req.headers ?? {})["x-taos-action"] !== "1") return { error: fail(403, "missing_action_header", "missing action header") };
  if (!(req.contentType ?? "").includes("application/json")) return { error: fail(415, "unsupported_media_type", "expected application/json") };
  let text: string;
  try {
    const body = JSON.parse(req.body ?? "") as { message?: unknown; idempotency_key?: unknown };
    if (typeof body.message !== "string" || typeof body.idempotency_key !== "string") return { error: fail(400, "bad_request", "message and idempotency_key are required") };
    text = body.message;
  } catch {
    return { error: fail(400, "bad_request", "body is not JSON") };
  }
  const r = chatReply(profile, text);
  if (r.status !== 200) return { error: fail(r.status, r.code ?? "bad_request", r.code ?? "bad_request") };
  return { frames: r.frames };
}

/** Overview events for the SSE stream of one session. */
export function streamOverviews(visible: Set<string>): { profile: string; overview: unknown }[] {
  const now = Date.now();
  return PROFILES.filter((p) => visible.has(p.name)).map((p) => ({
    profile: p.name,
    overview: withKill(buildOverview(store.get(p.name) as ProfileData, now, wobble())),
  }));
}

/** Stateful `log` event source for one stream: records appended since the last tick, oldest first. */
export function logStreamTick(profile: string, f: LogQuery): () => { profile: string; lines: unknown[]; dropped: boolean; rotated: boolean } {
  const data = store.get(profile) as ProfileData;
  let seq = logHead(startedAt, Date.now());
  return () => {
    const r = logTail(data.def, startedAt, Date.now(), seq);
    seq = r.seq;
    const lines = r.lines.filter((l) => logMatches(l, f));
    return { profile, lines: lines.slice(-200), dropped: lines.length > 200, rotated: false };
  };
}
