/**
 * U5 promotion mock (docs/specs/U5-ui-api.md, shapes from mock/fixtures/u5). All values invented.
 *
 * demo (paper): next shadow on a NEW profile (CLI only). hl-micro (live_micro): no next step,
 * demote to shadow refused while positions are open. spot-live (live): daemon down, not
 * evaluated. hl-shadow (shadow): next live_micro on this profile; ready once a paper profile is
 * given (the CLI's "pass --paper"). Stage timing: 900 s cool-off + 3600 s window; the mock-only
 * cookie `taos_mock_cooloff=<s>` shortens the cool-off (stored on the stage, so reads need no
 * cookie).
 */
import type { AuditEvent } from "../src/api/typesU2";
import type { CheckItem, Promotion, PromotionEvent, PromotionStage, StrategyEval } from "../src/api/typesU5";
import { PROFILES, type ProfileDef } from "./profiles";
import { iso } from "./rand";
import { fail, ok, page, type MockResponse } from "./respond";
import { done, err, killOverlay, MOCK_IDENTITY, type ActionOut, type ActionReq } from "./u3";
import { stagedIds as settingsPending } from "./u4settings";
import { liveSignificance, randomWarning } from "./q1";

const DELAY_S = 900;
const WINDOW_S = 3600;
const NAME = /^[a-z0-9][a-z0-9_-]{0,63}$/;
const LIVE = new Set(["live", "live_micro"]);

interface Stage {
  id: string;
  from: string;
  to: string;
  by: string;
  created: number;
  notBefore: number;
  expires: number;
  paper: string | null;
  script: string | null;
  closed: boolean;
}

interface State {
  current: string;
  running: string;
  stage: Stage | null;
  events: PromotionEvent[];
}

const states = new Map<string, State>();
let seq = 0;
const hex = (n: number) => (n >>> 0).toString(16).padStart(8, "0");
const nextHex = () => {
  seq += 1;
  return `${hex(seq * 2654435761)}${hex(seq * 40503 + 7)}`;
};

function stateOf(profile: string): State | null {
  const def = PROFILES.find((p) => p.name === profile);
  if (!def) return null;
  let st = states.get(profile);
  if (!st) {
    st = { current: def.mode, running: def.mode, stage: null, events: [] };
    states.set(profile, st);
  }
  return st;
}

export const modeOf = (profile: string): string | null => states.get(profile)?.current ?? null;

/** Called when the daemon restarts (settings mock): it now runs what config.yaml says. */
export function restartedU5(profile: string): void {
  const st = states.get(profile);
  if (st) states.set(profile, { ...st, running: st.current });
}

export function reset(): void {
  states.clear();
  seq = 0;
}

// ---------- evaluation ----------

interface Query {
  paper: string | null;
  script: string | null;
  baselines: boolean;
}

const item = (id: string, label: string, source: "cli" | "web", pass: boolean, value: string | null, threshold: string | null, detail: string): CheckItem => ({
  id,
  label,
  source,
  status: pass ? "pass" : "fail",
  value,
  threshold,
  detail,
});

function paperItems(): CheckItem[] {
  return [item("days_running", "days running", "cli", true, "21", ">= 14", "21 days since the first PnL snapshot"), item("closed_trades", "closed trades", "cli", false, "12", ">= 30", "12 of 30 closed trades")];
}

function shadowItems(def: ProfileDef, st: State, q: Query): CheckItem[] {
  const kill = killOverlay(def.name);
  const killScopes = kill?.active ? [...(kill.global ? ["global"] : []), ...Object.keys(kill.venues)] : [];
  const restart = st.current !== st.running;
  return [
    item("days_in_shadow", "days in shadow", "cli", true, "9", ">= 7", "9 of 7 days"),
    item("clean_reconciliation", "clean reconciliation", "cli", true, "0", "0", "no mismatch/error in the last 7 days"),
    item("compared_with_paper", "compared with paper", "cli", q.paper !== null, q.paper, null, q.paper ? `compared with ${q.paper}` : "pass --paper <profile>"),
    ...(q.paper ? [item("behaves_like_paper", "behaves like paper", "cli", true, "5/6", "matched > 0", "review the differences")] : []),
    item("kill_switch_off", "kill switch off", "web", killScopes.length === 0, killScopes.length ? killScopes.join(", ") : "none", "none", "no kill switch on the profile or a venue"),
    item("reconciliation_healthy", "reconciliation healthy now", "web", true, "hl: ok 37s", "ok, <= 180s", "every live venue reconciled recently without mismatch"),
    item("no_pending_tx_fees", "no pending tx fees", "web", true, "0", "0", "no unbooked transaction fee"),
    item("privilege_separation", "privilege separation", "web", true, null, null, "dashboard runs as taos-dash"),
    item("no_restart_pending", "no restart pending", "web", !restart, `${st.current} / ${st.running}`, "config = running", restart ? "restart taos run first" : "config mode equals running mode"),
    item("target_config_valid", "target config valid", "web", true, null, null, "config.yaml with mode: live_micro passes validation"),
    item("doctor:secrets", "doctor: secrets", "web", true, null, null, "every required secret is present (values never read)"),
    item("doctor:env_permissions", "doctor: env permissions", "web", true, "0600", "0600", ".env is private"),
    item("no_recent_loosening", "no risk loosening applied or staged in the last 24 h", "web", true, "0", "0 in 24 h", "no loosening applied or staged in the last 24 h"),
  ];
}

function metrics(seed: number) {
  return { net_return_pct: (1.1 + seed / 10).toFixed(2), max_drawdown_pct: "0.9", sharpe: "1.05", expectancy: "0.38", win_rate_pct: "54", trades: 11 + seed, llm_cost: "0.27" };
}

function evaluation(def: ProfileDef, q: Query, now: number): Promotion["evaluation"] {
  const strategies: StrategyEval[] = def.strategies.map((name, i) => {
    const m = metrics(i);
    const script = q.script ? { ...metrics(i + 2), llm_cost: "0" } : null;
    const behind = script !== null && Number(script.net_return_pct) > Number(m.net_return_pct);
    return {
      name,
      decision_mode: "llm_filter",
      ...m,
      buy_and_hold_pct: q.baselines ? "0.84" : null,
      script,
      script_note: script ? `recorded side-by-side run in profile ${q.script}` : null,
      warning: behind ? `${name} (llm_filter) does not beat its script version after fees and LLM cost (${m.net_return_pct}% vs ${script.net_return_pct}%).` : null,
      // Bentuk daemon (promote_eval): jendela journal + peringatan edge terpisah dari `warning`.
      significance: liveSignificance(name, i !== 0, now),
      significance_warning: i === 0 ? `${name}: ${randomWarning("0.9653")}.` : null,
    };
  });
  return { since: iso(now - 7 * 86_400_000), until: iso(now), baselines: q.baselines, notes: q.baselines ? ["buy & hold from closed candles"] : [], strategies };
}

function stageView(s: Stage | null, now: number): PromotionStage | null {
  if (!s || s.closed) return null;
  const state = now < s.notBefore ? "cooling_off" : now < s.expires ? "ready" : "expired";
  const remaining = state === "cooling_off" ? s.notBefore - now : state === "ready" ? s.expires - now : 0;
  return { id: s.id, from_mode: s.from, to_mode: s.to, staged_by: s.by, created_at: iso(s.created), not_before: iso(s.notBefore), expires_at: iso(s.expires), state, remaining_s: Math.ceil(remaining / 1000) };
}

const DEMOTE: Record<string, string[]> = { live_micro: ["shadow"], live: ["live_micro"] };

function evaluate(def: ProfileDef, st: State, q: Query, now: number): Promotion {
  const base = { profile: def.name, current_mode: st.current, running_mode: def.daemonRunning ? st.running : null, restart_required: def.daemonRunning && st.current !== st.running };
  if (!def.daemonRunning) {
    return { ...base, evaluated: false, reason: "daemon_down", next: null, demote: [], checklist: [], comparison: null, evaluation: null, warnings: [], guidance: "start taos run to evaluate the checklist, or use taos profile promote from a shell", stage: null, evaluated_at: null };
  }
  const common = { ...base, evaluated: true, reason: null, demote: DEMOTE[st.current] ?? [], evaluated_at: iso(now), stage: stageView(st.stage, now) };
  if (st.current === "paper") {
    const checklist = paperItems();
    const blocked = checklist.filter((c) => c.status !== "pass").map((c) => c.id);
    const next = { mode: "shadow", applies_here: false, ready: blocked.length === 0, delayed: false, delay_s: 0, commit_window_s: 0, confirm: ["profile", "mode"], blocked_by: blocked };
    const guidance = `paper -> shadow needs a NEW profile (journals start clean): taos init ${def.name}-shadow, copy the keys into its .env and the SKILL.md files, then run taos profile promote there.`;
    return { ...common, next, checklist, comparison: null, evaluation: evaluation(def, q, now), warnings: [], guidance };
  }
  if (st.current === "shadow") {
    const checklist = shadowItems(def, st, q);
    const blocked = checklist.filter((c) => c.status !== "pass").map((c) => c.id);
    const next = { mode: "live_micro", applies_here: true, ready: blocked.length === 0, delayed: true, delay_s: DELAY_S, commit_window_s: WINDOW_S, confirm: ["profile", "mode"], blocked_by: blocked };
    const comparison = q.paper ? { paper_profile: q.paper, matched: 6, agree: 5, agreement_pct: "83.33", disagreements: 1, only_profile: 0, only_paper: 2 } : null;
    const ev = evaluation(def, q, now);
    const warnings = [...(ev?.strategies.flatMap((x) => [x.warning, x.significance_warning].filter((w): w is string => !!w)) ?? []), "live checks (taos doctor --live) are not run from the web"];
    const guidance = "Promotion switches THIS profile to live_micro: real orders, equity_allocation as capital and the micro caps.";
    return { ...common, next, checklist, comparison, evaluation: ev, warnings, guidance };
  }
  const guidance = st.current === "live_micro" ? "live_micro -> live is blocked for everyone until the live-capital decision (T3)." : "live is the highest mode.";
  return { ...common, next: null, checklist: [], comparison: null, evaluation: null, warnings: [], guidance };
}

// ---------- reads ----------

function queryOf(q: URLSearchParams): Query | MockResponse {
  const paper = q.get("paper") || null;
  const script = q.get("script") || null;
  if ((paper && !NAME.test(paper)) || (script && !NAME.test(script))) return fail(400, "bad_request", "bad profile name");
  const b = q.get("baselines");
  if (b !== null && b !== "true" && b !== "false") return fail(400, "bad_request", "baselines must be true or false");
  return { paper, script, baselines: b === "true" };
}

export function read(def: ProfileDef, rest: string, q: URLSearchParams): MockResponse | null {
  if (rest !== "promotion" && rest !== "promotion/history") return null;
  const st = stateOf(def.name) as State;
  if (rest === "promotion/history") return page(st.events, q);
  const query = queryOf(q);
  if ("status" in query) return query;
  return ok(evaluate(def, st, query, Date.now()));
}

// ---------- actions ----------

function record(st: State, actionId: string, e: Partial<PromotionEvent> & { event: string }): void {
  const ev: PromotionEvent = {
    id: `pe-${nextHex()}`,
    at: iso(Date.now()),
    from_mode: null,
    to_mode: null,
    stage_id: null,
    actor: `operator:web:${MOCK_IDENTITY.login}`,
    source: "web",
    login: MOCK_IDENTITY.login,
    action_id: actionId,
    code: e.event,
    detail: null,
    failed: [],
    not_before: null,
    expires_at: null,
    backup: null,
    ...e,
  };
  st.events = [ev, ...st.events];
}

const GATES: [string, string][] = [
  ["kill_switch_off", "kill_switch_active"],
  ["reconciliation_healthy", "reconciliation_unhealthy"],
  ["no_pending_tx_fees", "tx_fees_pending"],
  ["privilege_separation", "privsep_missing"],
  ["no_restart_pending", "restart_pending"],
];

/** First failing gate's code, then `not_ready` for anything else not passing; null = all pass. */
function gateRefusal(p: Promotion): { code: string; failed: string[] } | null {
  const failed = p.checklist.filter((c) => c.status !== "pass").map((c) => c.id);
  if (failed.length === 0) return null;
  const gate = GATES.find(([id]) => failed.includes(id));
  return { code: gate ? gate[1] : "not_ready", failed };
}

function refuse(st: State, id: string, code: string, message: string, extra: Partial<PromotionEvent> = {}): ActionOut {
  record(st, id, { event: "refused", code, detail: message, ...extra });
  return err(409, "refused", { action_id: id, result_code: code, message });
}

const backupName = (now: number) => `config.yaml.${iso(now).replace(/[-:]/g, "").replace(/\.\d+/, "")}`;

function promote(def: ProfileDef, st: State, req: ActionReq, id: string, now: number): ActionOut {
  const b = req.body;
  const paper = typeof b.paper_profile === "string" ? b.paper_profile : null;
  const script = typeof b.script_profile === "string" ? b.script_profile : null;
  if ((paper && !NAME.test(paper)) || (script && !NAME.test(script)) || typeof b.target !== "string") return err(400, "bad_request");
  const p = evaluate(def, st, { paper, script, baselines: false }, now);
  const modes = { from_mode: st.current, to_mode: b.target };
  if (!p.next) return refuse(st, id, "no_promotion", "no higher mode for this profile", modes);
  if (b.target !== p.next.mode) return refuse(st, id, "target_mismatch", `next mode is ${p.next.mode}`, modes);
  if (!p.next.applies_here) return refuse(st, id, "new_profile_required", p.guidance ?? "a new profile is required", modes);
  const gate = gateRefusal(p);
  if (gate) return refuse(st, id, gate.code, `checklist items not passing: ${gate.failed.join(", ")}`, { ...modes, failed: gate.failed });
  if (st.stage && !st.stage.closed && now < st.stage.expires) return refuse(st, id, "already_staged", "another promotion is staged", modes);
  const cookie = Number(req.cookies.taos_mock_cooloff);
  const delay = Number.isFinite(cookie) && cookie >= 0 && req.cookies.taos_mock_cooloff !== undefined ? cookie : DELAY_S;
  const stage: Stage = { id: `ps-${nextHex()}`, from: st.current, to: b.target, by: MOCK_IDENTITY.login, created: now, notBefore: now + delay * 1000, expires: now + (delay + WINDOW_S) * 1000, paper, script, closed: false };
  st.stage = stage;
  record(st, id, { event: "staged", ...modes, code: "staged", stage_id: stage.id, not_before: iso(stage.notBefore), expires_at: iso(stage.expires) });
  return done(id, "staged", { stage_id: stage.id, from_mode: stage.from, to_mode: stage.to, not_before: iso(stage.notBefore), expires_at: iso(stage.expires), delay_s: delay }, "accepted");
}

function commit(def: ProfileDef, st: State, req: ActionReq, id: string, now: number): ActionOut {
  const s = st.stage;
  if (!s || s.id !== req.body.stage_id) return err(409, "refused", { action_id: id, result_code: "stage_not_found", message: "stage not found" });
  if (s.closed) return err(409, "refused", { action_id: id, result_code: "stage_not_pending", message: "stage is finished" });
  if (req.body.confirm_mode !== s.to) return err(400, "confirm_mismatch");
  const modes = { from_mode: s.from, to_mode: s.to, stage_id: s.id };
  if (now < s.notBefore) return refuse(st, id, "cool_off", `the cool-off is still running: commit possible in ${Math.ceil((s.notBefore - now) / 1000)}s`, modes);
  if (now >= s.expires) return refuse(st, id, "stage_expired", "the commit window has passed", modes);
  const gate = gateRefusal(evaluate(def, st, { paper: s.paper, script: s.script, baselines: false }, now));
  if (gate) return refuse(st, id, gate.code, `checklist items not passing: ${gate.failed.join(", ")}`, { ...modes, failed: gate.failed });
  const backup = backupName(now);
  st.stage = { ...s, closed: true };
  st.current = s.to;
  record(st, id, { event: "applied", ...modes, code: "applied", backup });
  return done(id, "applied", { stage_id: s.id, from_mode: s.from, to_mode: s.to, backup, restart_required: true });
}

function demote(def: ProfileDef, st: State, req: ActionReq, id: string, now: number): ActionOut {
  const target = req.body.target;
  const modes = { from_mode: st.current, to_mode: typeof target === "string" ? target : null };
  if (typeof target !== "string" || !(DEMOTE[st.current] ?? []).includes(target)) return refuse(st, id, "not_demotable", "target is not a lower mode of this profile", modes);
  // Mock: every live profile except spot-live (no positions) holds open positions.
  if (LIVE.has(st.running) && def.name !== "spot-live") return refuse(st, id, "positions_open", "close the open positions first (panic); native stops stay at the venue", modes);
  const cancelled = st.stage && !st.stage.closed ? st.stage.id : null;
  if (st.stage && cancelled) {
    record(st, id, { event: "cancelled", from_mode: st.stage.from, to_mode: st.stage.to, stage_id: cancelled, code: "cancelled" });
    st.stage = { ...st.stage, closed: true };
  }
  const backup = backupName(now);
  st.current = target;
  record(st, id, { event: "demoted", ...modes, code: "demoted", backup });
  // Review M2: staged setting loosenings are neither applied nor cancelled by a demotion.
  const pending = settingsPending(def.name);
  const warning = pending.length > 0 ? `${pending.length} staged loosening(s) stay pending and keep their due time; demoting does not apply or cancel them` : null;
  return done(id, "demoted", { from_mode: modes.from_mode, to_mode: target, backup, restart_required: true, cancelled_stage: cancelled, pending_settings: pending, warning });
}

export function run(req: ActionReq, def: ProfileDef, id: string): ActionOut | null {
  const st = stateOf(def.name);
  if (!st) return null;
  const now = Date.now();
  switch (req.name) {
    case "promote":
      return promote(def, st, req, id, now);
    case "promote-commit":
      return commit(def, st, req, id, now);
    case "promote-cancel": {
      const s = st.stage;
      if (!s || s.id !== req.body.stage_id) return err(409, "refused", { action_id: id, result_code: "stage_not_found", message: "stage not found" });
      if (s.closed) return err(409, "refused", { action_id: id, result_code: "stage_not_pending", message: "stage is finished" });
      st.stage = { ...s, closed: true };
      record(st, id, { event: "cancelled", from_mode: s.from, to_mode: s.to, stage_id: s.id, code: "cancelled" });
      return done(id, "cancelled", { stage_id: s.id });
    }
    case "demote":
      return demote(def, st, req, id, now);
    default:
      return null;
  }
}

export const audit = (profile: string): AuditEvent[] =>
  (states.get(profile)?.events ?? []).map((e) => ({
    id: `promotion:${e.id}`,
    at: e.at,
    kind: "promotion",
    summary_code: `promotion_${e.event}`,
    actor: e.actor,
    profile,
    venue: null,
    symbol: null,
    ref: { type: "promotion_event", id: e.id },
    fields: { event: e.event, from_mode: e.from_mode, to_mode: e.to_mode, code: e.code, source: e.source, stage_id: e.stage_id, detail: e.detail },
  }));
