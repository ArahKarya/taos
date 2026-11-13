/**
 * A1 autopilot mock (docs/specs/A1-autopilot.md §5.1, shapes from mock/fixtures/a1 = copies of
 * tests/fixtures/ui_api/a1). All values invented; codes and texts follow the backend.
 *
 * Per profile: `demo` ON (paper, every verdict + system rows), `hl-micro` HALTED (daily loss),
 * `spot-live` OFF (old decisions), `hl-shadow` answers 404 like an older daemon.
 * Cookie `taos_mock_autopilot=on|off|halted|na` forces one state on every profile.
 * Action `autopilot-off` (class `control`): on/halted → off (`turned_off`), off → `already_off`;
 * both `200 done` with `{state, previous, since, reason}` and an `off` system row.
 */
import type { Autopilot, AutopilotDecision, AutopilotState } from "../src/api/typesA1";
import type { FieldValue, SettingsField } from "../src/api/typesU4";
import type { ProfileDef } from "./profiles";
import { iso } from "./rand";
import { fail, ok, type MockResponse } from "./respond";
import type { ActionOut, ActionReq } from "./u3";

const MIN = 60_000;
const HOUR = 60 * MIN;
const WIB = 7 * HOUR;

type Forced = AutopilotState | "na";

interface State {
  state: AutopilotState;
  reason: string | null;
  since: number | null;
  decisions: AutopilotDecision[];
}

const store = new Map<string, State>();

const INITIAL: Record<string, AutopilotState | "na"> = { demo: "on", "hl-micro": "halted", "spot-live": "off", "hl-shadow": "na" };
const ENABLED = "enabled in config.yaml";
const DISABLED = "disabled in config.yaml (autopilot.enabled: false)";
const HALTED = "daily_loss: daily loss 2.14% >= 2.00%";

const cycleId = (at: number): string => {
  const d = new Date(at);
  const p = (n: number) => String(n).padStart(2, "0");
  return `ap-${d.getUTCFullYear()}${p(d.getUTCMonth() + 1)}${p(d.getUTCDate())}T${p(d.getUTCHours())}${p(d.getUTCMinutes())}-3fa9c1`;
};

type Row = Omit<AutopilotDecision, "id" | "at" | "cycle_id" | "strategy" | "params" | "reason"> & Partial<Pick<AutopilotDecision, "strategy" | "params" | "reason">>;
const dec = (id: number, at: number, x: Row): AutopilotDecision => ({ id, at: iso(at), cycle_id: cycleId(at - (at % (6 * HOUR))), strategy: null, params: null, reason: null, ...x });

/** Every verdict and the system rows the backend writes (skip, invalid_output, restart). */
function decisionsFor(def: ProfileDef, now: number): AutopilotDecision[] {
  const s0 = def.strategies[0] ?? "momentum";
  const s1 = def.strategies[1] ?? s0;
  const c0 = now - 40 * MIN;
  const c1 = c0 - 6 * HOUR;
  const c2 = c1 - 6 * HOUR;
  return [
    dec(52, c0 + 3000, { action: "restart", verdict: "applied", reason: `apply tune ${s0} applied`, detail: "daemon-restart: restarting" }),
    dec(51, c0 + 2000, { action: "tune", strategy: s0, params: { "signals.0.fast": 15, "stop.mult": "1.5" }, reason: `${s0}: recent 30 trades lag the trend; faster entry and a tighter stop.`, verdict: "applied", detail: "strategy-activate: activated" }),
    dec(50, c0 + 1500, { action: "tune", strategy: s0, params: { "sizing.pct": "3" }, reason: "raise sizing after a good week", verdict: "rejected", detail: "sizing_up: sizing.pct may not increase" }),
    dec(49, c0 + 1000, { action: "backtest", strategy: s1, params: { mode: "walkforward", days: 180, grid: ["signals.0.period=10,14"] }, reason: `${s1} has 9 live episodes; check the edge out of sample before activating.`, verdict: "applied", detail: "backtest: queued" }),
    dec(48, c1 + 2000, { action: "activate", strategy: s1, params: {}, reason: `activate ${s1}: suggestive Q1 result`, verdict: "rejected", detail: `cooldown: ${s1} changed 9 h ago; 24 h between changes` }),
    dec(47, c1 + 1000, { action: "pause", strategy: s0, params: {}, reason: "recent 30 trades are random-like (p_adj 0.96)", verdict: "failed", detail: "strategy-pause: internal: OSError" }),
    dec(46, c2 + 2000, { action: "hold", params: {}, reason: "No strategy has new evidence since the last cycle; holding.", verdict: "skipped", detail: "hold" }),
    dec(45, c2 + 1000, { action: "invalid_output", verdict: "rejected", detail: "not JSON: Expecting value: line 1 column 1 (char 0)" }),
    dec(44, c2 - 6 * HOUR, { action: "skip", verdict: "skipped", detail: "pending_fees: 1 transaction fee(s) unbooked" }),
    dec(43, c2 - 12 * HOUR, { action: "activate", strategy: "grid-unknown", params: {}, reason: "try a grid strategy", verdict: "rejected", detail: "unknown_strategy: strategy 'grid-unknown' does not exist or does not load" }),
  ];
}

function initial(def: ProfileDef, now: number, forced: Forced | null): State | null {
  const st = forced ?? INITIAL[def.name] ?? "off";
  if (st === "na") return null;
  const all = decisionsFor(def, now);
  if (st === "on") return { state: "on", reason: ENABLED, since: now - 2 * 24 * HOUR, decisions: all };
  if (st === "halted") {
    const halt = dec(53, now - 25 * MIN, { action: "halt", verdict: "applied", detail: HALTED });
    return { state: "halted", reason: HALTED, since: now - 25 * MIN, decisions: [halt, ...all.slice(1, 6)] };
  }
  return { state: "off", reason: DISABLED, since: now - 9 * 24 * HOUR, decisions: all.slice(6) };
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
const CHANGING = new Set(["activate", "pause", "tune"]);
const COUNTED = new Set(["applied", "failed"]);

/** Start of the WIB day holding `now` (the backend counts quota per WIB day). */
const dayStart = (now: number): number => now - ((now + WIB) % (24 * HOUR));

function view(st: State, now: number): Autopilot {
  const today = st.decisions.filter((d) => Date.parse(d.at) >= dayStart(now) && COUNTED.has(d.verdict));
  return {
    state: st.state,
    reason: st.reason,
    since: st.since === null ? null : iso(st.since),
    next_cycle_at: st.state === "on" ? iso(now + (INTERVAL_MIN - 40) * MIN) : null,
    quota: {
      actions_used: today.filter((d) => CHANGING.has(d.action)).length,
      actions_max: 5,
      backtests_used: today.filter((d) => d.action === "backtest").length,
      backtests_max: 6,
    },
    decisions: st.decisions.slice(0, 50),
  };
}

/** GET `autopilot` (null = not this module's route). */
export function read(def: ProfileDef, rest: string, cookies: Record<string, string>, empty: boolean): MockResponse | null {
  if (rest !== "autopilot") return null;
  const st = stateOf(def, cookies);
  if (!st) return fail(404, "not_found", "not found");
  const now = Date.now();
  if (empty) return ok({ ...view(st, now), state: "off", reason: DISABLED, since: null, next_cycle_at: null, decisions: [] });
  return ok(view(st, now));
}

/** `autopilot-off` after the U3 checks (identity, keys, typed name, idempotency). */
export function run(req: ActionReq, def: ProfileDef, actionId: string): ActionOut | null {
  if (req.name !== "autopilot-off") return null;
  const st = stateOf(def, req.cookies);
  if (!st) return { status: 404, error: { code: "not_found", message: "not found" } };
  const previous = st.state;
  const now = Date.now();
  const reason = "turned off from the web by alice@example.com";
  const id = Math.max(0, ...st.decisions.map((d) => d.id)) + 1;
  st.state = "off";
  st.reason = reason;
  st.since = now;
  st.decisions = [{ id, cycle_id: `web-${actionId}`, at: iso(now), action: "off", strategy: null, params: null, reason: null, verdict: "applied", detail: `${previous} -> off: ${reason}` }, ...st.decisions];
  const code = previous === "off" ? "already_off" : "turned_off";
  return { status: 200, data: { action_id: actionId, status: "done", result_code: code, replayed: false, result: { state: "off", previous, since: iso(now), reason } } };
}

export function reset(): void {
  store.clear();
}

/** Whether `autopilot.enabled` is true in the mock config.yaml of this profile (halted keeps it on). */
export const enabledInConfig = (def: ProfileDef): boolean => INITIAL[def.name] === "on" || INITIAL[def.name] === "halted";

type Meta = Pick<SettingsField, "path" | "label" | "kind" | "unit" | "min" | "max" | "description" | "direction" | "default">;
const field = (m: Meta, value: FieldValue, inFile: boolean): SettingsField => ({ choices: null, limit_kind: "risk", apply: "restart", ...m, value, in_file: inFile });

/**
 * The `autopilot` group exactly as `src/taos/settings/fields.py` + the `/settings` handler emit it
 * (labels, units, bounds, schema descriptions, `limit_kind: risk`); checked against
 * mock/fixtures/a1/settings_autopilot.json. Only `value`/`in_file` vary per mock profile.
 */
const AUTOPILOT_FIELDS: readonly Meta[] = [
  { path: "autopilot.enabled", label: "Autopilot on (DANGEROUS)", kind: "bool", unit: null, min: null, max: null, description: "BERBAHAYA: LLM boleh mengaktifkan/menjeda/menyetel strategi", direction: "true_loosens", default: false },
  { path: "autopilot.interval_minutes", label: "Autopilot cycle every", kind: "int", unit: "min", min: "60", max: "1440", description: "jarak antar siklus keputusan", direction: "lower_loosens", default: 360 },
  { path: "autopilot.max_active", label: "Autopilot max active strategies", kind: "int", unit: "count", min: "1", max: "5", description: "strategi aktif maks yang dikelola", direction: "higher_loosens", default: 3 },
  { path: "autopilot.max_actions_per_day", label: "Autopilot actions per day", kind: "int", unit: "per_day", min: "1", max: "20", description: "aksi pengubah maks per hari (WIB)", direction: "higher_loosens", default: 5 },
  { path: "autopilot.max_backtests_per_day", label: "Autopilot backtests per day", kind: "int", unit: "per_day", min: "0", max: "20", description: "backtest maks per hari (WIB)", direction: "higher_loosens", default: 6 },
  { path: "autopilot.cooldown_hours", label: "Autopilot cooldown per strategy", kind: "int", unit: "h", min: "1", max: "168", description: "jeda per strategi antar aksi pengubah", direction: "lower_loosens", default: 24 },
  { path: "autopilot.stop_on_daily_loss_pct", label: "Autopilot stops at daily loss", kind: "decimal", unit: "pct", min: "0", max: "100", description: "autopilot mati bila rugi hari ini >= ini (% ekuitas)", direction: "higher_loosens", default: "2" },
  { path: "autopilot.stop_on_drawdown_pct", label: "Autopilot stops at drawdown", kind: "decimal", unit: "pct", min: "0", max: "100", description: "autopilot mati bila drawdown >= ini (% ekuitas puncak)", direction: "higher_loosens", default: "6" },
];

/** The `autopilot` group of the U4a settings model: defaults, `enabled` and `in_file` per profile. */
export function autopilotSection(def: ProfileDef): { key: string; title: string; fields: SettingsField[] } {
  const on = enabledInConfig(def);
  return {
    key: "autopilot",
    title: "Autopilot",
    fields: AUTOPILOT_FIELDS.map((m) => (m.path === "autopilot.enabled" ? field(m, on, on) : field(m, m.default, false))),
  };
}
