/**
 * A1 autopilot mock (docs/specs/A1-autopilot.md §5). All values invented.
 *
 * Per profile: `demo` ON (paper, mixed verdicts), `hl-micro` HALTED (daily loss), `spot-live`
 * OFF (one old decision), `hl-shadow` answers 404 like an older daemon without the autopilot.
 * Cookie `taos_mock_autopilot=on|off|halted|na` forces one state on every profile.
 * Action `autopilot-off`: on → off (`turned_off`), anything else → 409 refused `already_off`.
 */
import type { Autopilot, AutopilotDecision, AutopilotState } from "../src/api/typesA1";
import type { FieldValue, SettingsField } from "../src/api/typesU4";
import type { ProfileDef } from "./profiles";
import { iso } from "./rand";
import { fail, ok, type MockResponse } from "./respond";
import type { ActionOut, ActionReq } from "./u3";

const MIN = 60_000;
const HOUR = 60 * MIN;

type Forced = AutopilotState | "na";

interface State {
  state: AutopilotState;
  reason: string | null;
  since: number;
  decisions: AutopilotDecision[];
}

const store = new Map<string, State>();

const INITIAL: Record<string, AutopilotState | "na"> = { demo: "on", "hl-micro": "halted", "spot-live": "off", "hl-shadow": "na" };

const dec = (n: number, at: number, x: Omit<AutopilotDecision, "id" | "at" | "cycle_id"> & { cycle: number }): AutopilotDecision => {
  const { cycle, ...rest } = x;
  return { id: n, at: iso(at), cycle_id: `cyc-${String(cycle).padStart(6, "0")}`, ...rest };
};

/** Mixed verdicts: applied, rejected by a guard, skipped (quota/cooldown), failed (executor). */
function decisionsFor(def: ProfileDef, now: number): AutopilotDecision[] {
  const s0 = def.strategies[0] ?? "momentum";
  const s1 = def.strategies[1] ?? s0;
  return [
    dec(48, now - 40 * MIN, { cycle: 112, action: "tune", strategy: s0, params: { "signals.rsi.period": 16, "stop.mult": "1.8" }, reason: `${s0}: 30-day win rate fell while ATR rose; a slower RSI should cut noise entries.`, verdict: "applied", detail: "new version v7 staged and activated with the same sha256" }),
    dec(47, now - 40 * MIN, { cycle: 112, action: "tune", strategy: s0, params: { "sizing.pct": "3" }, reason: "raise sizing after a good week", verdict: "rejected", detail: "sizing.pct may not increase (validator)" }),
    dec(46, now - 40 * MIN, { cycle: 112, action: "backtest", strategy: s1, params: { mode: "walkforward", days: 180, grid: { "signals.band.k": ["1.5", "2", "2.5"] } }, reason: `${s1} has 9 live episodes; a walk-forward gives evidence before any activation.`, verdict: "applied", detail: "job bt-7a31c0e2 queued" }),
    dec(45, now - 6 * HOUR - 40 * MIN, { cycle: 111, action: "activate", strategy: s1, params: null, reason: `activate ${s1}: suggestive Q1 result`, verdict: "skipped", detail: "cooldown: last change 9 h ago (24 h required)" }),
    dec(44, now - 6 * HOUR - 40 * MIN, { cycle: 111, action: "pause", strategy: s0, params: null, reason: "recent 30 trades are random-like (p_adj 0.96)", verdict: "failed", detail: "executor: daemon_unavailable (socket timeout); nothing changed" }),
    dec(43, now - 12 * HOUR - 40 * MIN, { cycle: 110, action: "hold", strategy: null, params: null, reason: "No strategy has new evidence since the last cycle; holding.", verdict: "applied", detail: null }),
    dec(42, now - 18 * HOUR - 40 * MIN, { cycle: 109, action: "activate", strategy: "grid-unknown", params: null, reason: "try a grid strategy", verdict: "rejected", detail: "strategy does not exist" }),
  ];
}

function initial(def: ProfileDef, now: number, forced: Forced | null): State | null {
  const st = forced ?? INITIAL[def.name] ?? "off";
  if (st === "na") return null;
  const all = decisionsFor(def, now);
  if (st === "on") return { state: "on", reason: null, since: now - 2 * 24 * HOUR, decisions: all };
  if (st === "halted") return { state: "halted", reason: "daily loss 2.14% >= stop_on_daily_loss_pct 2", since: now - 25 * MIN, decisions: all.slice(0, 5) };
  return { state: "off", reason: null, since: now - 9 * 24 * HOUR, decisions: all.slice(5) };
}

function forcedOf(cookies: Record<string, string>): Forced | null {
  const v = cookies.taos_mock_autopilot;
  return v === "on" || v === "off" || v === "halted" || v === "na" ? v : null;
}

function stateOf(def: ProfileDef, cookies: Record<string, string>, now = Date.now()): State | null {
  const forced = forcedOf(cookies);
  const key = `${def.name}:${forced ?? ""}`;
  if (!store.has(key)) {
    const st = initial(def, now, forced);
    if (!st) return null;
    store.set(key, st);
  }
  return store.get(key) ?? null;
}

const INTERVAL_MIN = 360;

function view(st: State, now: number): Autopilot {
  const used = st.decisions.filter((d) => Date.parse(d.at) > now - 24 * HOUR);
  const changes = used.filter((d) => d.verdict === "applied" && d.action !== "backtest" && d.action !== "hold").length;
  const backtests = used.filter((d) => d.verdict === "applied" && d.action === "backtest").length;
  return {
    state: st.state,
    reason: st.reason,
    since: iso(st.since),
    next_cycle_at: st.state === "on" ? iso(now + (INTERVAL_MIN - 40) * MIN) : null,
    quota: { actions_used: changes, actions_max: 5, backtests_used: backtests, backtests_max: 6 },
    decisions: st.decisions.slice(0, 50),
  };
}

/** GET `autopilot` (null = not this module's route). */
export function read(def: ProfileDef, rest: string, cookies: Record<string, string>, empty: boolean): MockResponse | null {
  if (rest !== "autopilot") return null;
  const st = stateOf(def, cookies);
  if (!st) return fail(404, "not_found", "not found");
  const now = Date.now();
  return ok(empty ? { ...view(st, now), state: "off", reason: null, next_cycle_at: null, decisions: [] } : view(st, now));
}

/** `autopilot-off` after the U3 checks (identity, keys, typed name, idempotency). */
export function run(req: ActionReq, def: ProfileDef, actionId: string): ActionOut | null {
  if (req.name !== "autopilot-off") return null;
  const st = stateOf(def, req.cookies);
  if (!st) return { status: 404, error: { code: "not_found", message: "not found" } };
  if (st.state !== "on") return { status: 409, error: { code: "refused", message: "refused", action_id: actionId, result_code: "already_off" } };
  const previous = st.state;
  st.state = "off";
  st.reason = "turned off by operator (web)";
  st.since = Date.now();
  return { status: 200, data: { action_id: actionId, status: "done", result_code: "turned_off", replayed: false, result: { state: "off", previous } } };
}

export function reset(): void {
  store.clear();
}

/** Whether `autopilot.enabled` is true in the mock config.yaml of this profile (halted keeps it on). */
export const enabledInConfig = (def: ProfileDef): boolean => INITIAL[def.name] === "on" || INITIAL[def.name] === "halted";

type F = Omit<SettingsField, "apply" | "in_file" | "choices" | "label" | "limit_kind"> & { label: string };
const f = (x: F): SettingsField => ({ apply: "restart", in_file: true, choices: null, limit_kind: "autopilot", ...x });
const int = (path: string, label: string, unit: string, min: string, max: string, value: number, direction: string, description: string) =>
  f({ path, label, kind: "int", unit, min, max, value, default: value, direction, description });
const pct = (path: string, label: string, value: string, description: string) => f({ path, label, kind: "decimal", unit: "pct", min: "0", max: "100", value, default: value, direction: "higher_loosens", description });

/** The `autopilot` group of the U4a settings model (§1 keys, ranges, directions). */
export function autopilotSection(def: ProfileDef): { key: string; title: string; fields: SettingsField[] } {
  const on: FieldValue = enabledInConfig(def);
  return {
    key: "autopilot",
    title: "Autopilot",
    fields: [
      f({ path: "autopilot.enabled", label: "Autopilot enabled", kind: "bool", unit: null, min: null, max: null, value: on, default: false, direction: "true_loosens", description: "LLM mengelola strategi sendiri (aktifkan/jeda/tune/backtest)" }),
      int("autopilot.interval_minutes", "Cycle interval", "min", "60", "1440", 360, "lower_loosens", "jarak antar siklus keputusan"),
      int("autopilot.max_active", "Max active", "count", "1", "5", 3, "higher_loosens", "strategi aktif yang boleh dikelola sekaligus"),
      int("autopilot.max_actions_per_day", "Max actions per day", "per_day", "1", "20", 5, "higher_loosens", "aksi yang mengubah sesuatu (backtest dihitung terpisah)"),
      int("autopilot.max_backtests_per_day", "Max backtests per day", "per_day", "0", "20", 6, "higher_loosens", "backtest yang boleh dijalankan autopilot per hari"),
      int("autopilot.cooldown_hours", "Cooldown", "h", "1", "168", 24, "lower_loosens", "jeda per strategi antara dua aksi pengubah"),
      pct("autopilot.stop_on_daily_loss_pct", "Stop on daily loss", "2", "autopilot mati bila rugi hari ini ≥ ini (harus di bawah batas rugi harian)"),
      pct("autopilot.stop_on_drawdown_pct", "Stop on drawdown", "6", "autopilot mati bila drawdown ≥ ini (harus di bawah batas drawdown)"),
    ],
  };
}
