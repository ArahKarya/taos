/**
 * U4a settings + API keys + restart mock (docs/specs/U4-settings-api.md, shapes from
 * mock/fixtures/u4/settings). The daemon's rules over in-memory state: stale_base on a changed
 * file hash, loosening in live/live_micro staged 1800 s (replacing an older stage of the same
 * path), tightening drops a staged row, write-only secrets, and a restart that takes the daemon
 * down for a few seconds and comes back on the file's config. All values invented.
 */
import type { AuditEvent } from "../src/api/typesU2";
import type { FieldValue, SettingsField } from "../src/api/typesU4";
import type { ProfileDef } from "./profiles";
import { iso } from "./rand";
import { mockSha, ok, type MockResponse } from "./respond";
import { done, err, MOCK_IDENTITY, type ActionOut, type ActionReq } from "./u3";
import { CLI_ONLY, directionOf, inRange, KNOWN_SECRETS, secretRuleBroken, sectionsFor, typeOk } from "./u4settingsModel";
import * as promotion from "./u5";

const DELAY_S = 1800;
const RESTART_MS = 4000;
const STAGED_ID = /^st-[0-9a-f]{16}$/;

interface Staged {
  id: string;
  path: string;
  op: "set" | "allowlist_add";
  value: FieldValue;
  old: FieldValue;
  actionId: string;
  created: number;
  due: number;
}

interface State {
  values: Map<string, FieldValue>;
  inFile: Set<string>;
  version: number;
  runningHash: string;
  startedAt: number;
  staged: Staged[];
  recovery: { at: string; reason: string; restored_backup: string; failed_hash: string } | null;
  secrets: Map<string, { set: boolean; changedAt: string | null }>;
  envChanged: boolean;
  restartUntil: number;
  audit: AuditEvent[];
}

const states = new Map<string, State>();
let seq = 0;
const nextHex = () => {
  seq += 1;
  return `${((seq * 2654435761) >>> 0).toString(16).padStart(8, "0")}${((seq * 40503 + 11) >>> 0).toString(16).padStart(8, "0")}`;
};

const REQUIRED: Record<string, string[]> = {
  demo: ["ANTHROPIC_API_KEY"],
  "hl-micro": ["ANTHROPIC_API_KEY", "HYPERLIQUID_ACCOUNT_ADDRESS", "HYPERLIQUID_API_WALLET_KEY", "TELEGRAM_BOT_TOKEN"],
  "spot-live": ["ANTHROPIC_API_KEY"],
  "hl-shadow": ["ANTHROPIC_API_KEY", "HYPERLIQUID_ACCOUNT_ADDRESS"],
};

function fieldsOf(def: ProfileDef): SettingsField[] {
  return sectionsFor(def).flatMap((s) => s.fields);
}

function initial(def: ProfileDef, now: number): State {
  const fields = fieldsOf(def);
  const values = new Map(fields.map((f) => [f.path, f.value]));
  const required = REQUIRED[def.name] ?? [];
  const secrets = new Map(KNOWN_SECRETS.map((k) => [k.name, { set: required.includes(k.name) || k.name === "GITHUB_TOKEN", changedAt: k.name === "ANTHROPIC_API_KEY" ? iso(now - 26 * 3_600_000) : null }]));
  const st: State = { values, inFile: new Set(fields.filter((f) => f.in_file).map((f) => f.path)), version: 1, runningHash: "", startedAt: now - 5 * 3_600_000, staged: [], recovery: null, secrets, envChanged: false, restartUntil: 0, audit: [] };
  st.runningHash = configHash(def, st);
  if (def.name === "hl-micro") {
    st.recovery = { at: iso(now - 3 * 3_600_000), reason: "taos run failed to load the config: risk.max_leverage: must be <= 20", restored_backup: "config.yaml.20261112T020000Z", failed_hash: mockSha("failed-config") };
  }
  return st;
}

function stateOf(def: ProfileDef): State {
  let st = states.get(def.name);
  if (!st) {
    st = initial(def, Date.now());
    states.set(def.name, st);
  }
  return st;
}

export function reset(): void {
  states.clear();
  seq = 0;
}

const modeOf = (def: ProfileDef): string => promotion.modeOf(def.name) ?? def.mode;
const delayApplies = (def: ProfileDef) => modeOf(def) === "live" || modeOf(def) === "live_micro";
const fileHash = (def: ProfileDef, st: State) => mockSha(`file:${def.name}:${st.version}:${modeOf(def)}`);
function configHash(def: ProfileDef, st: State): string {
  return mockSha(`cfg:${def.name}:${modeOf(def)}:${JSON.stringify([...st.values.entries()])}`);
}

function addAudit(st: State, profile: string, summary: string, actionId: string | null, fields: Record<string, unknown>, actor = `web:${MOCK_IDENTITY.login}`): void {
  const id = `sc-${nextHex()}`;
  const row = {
    id: `settings_change:${id}`,
    at: iso(Date.now()),
    kind: "settings_change",
    summary_code: summary,
    actor,
    profile,
    venue: null,
    symbol: null,
    ref: { type: "settings_change", id },
    fields: { action_id: actionId, login: actor === "system" ? null : MOCK_IDENTITY.login, paths: [], secret: null, old_file_hash: null, new_file_hash: null, old_config_hash: null, new_config_hash: null, backup: null, detail: null, ...fields },
  } as AuditEvent;
  st.audit = [row, ...st.audit];
}

/** Due staged rows are written on top of the CURRENT file (the daemon checks every 15 s). */
function applyDue(def: ProfileDef, st: State, now: number): void {
  const due = st.staged.filter((s) => s.due <= now);
  if (due.length === 0) return;
  for (const s of due) {
    const cur = st.values.get(s.path);
    const value = s.op === "allowlist_add" && Array.isArray(cur) && Array.isArray(s.value) ? [...cur, ...s.value.filter((x) => !cur.includes(x))] : s.value;
    st.values = new Map(st.values).set(s.path, value);
    st.inFile.add(s.path);
    st.version += 1;
    addAudit(st, def.name, "settings_staged_applied", s.actionId, { paths: [s.path], new_file_hash: fileHash(def, st) }, "system");
  }
  st.staged = st.staged.filter((s) => s.due > now);
}

function running(def: ProfileDef, st: State, now: number) {
  if (!def.daemonRunning || now < st.restartUntil) return { daemon: "down", config_hash: null, started_at: null, restart_required: null };
  return { daemon: "up", config_hash: st.runningHash, started_at: iso(st.startedAt), restart_required: st.runningHash !== configHash(def, st) };
}

function settingsView(def: ProfileDef, st: State, now: number) {
  const sections = sectionsFor(def).map((s) => ({ ...s, fields: s.fields.map((f) => ({ ...f, value: st.values.get(f.path) ?? f.value, in_file: st.inFile.has(f.path) })) }));
  return {
    mode: modeOf(def),
    file: { config_hash: configHash(def, st), file_hash: fileHash(def, st), modified_at: iso(st.startedAt + st.version * 60_000), valid: true, issues: [], comments_preserved: false },
    running: running(def, st, now),
    loosen_delay_s: DELAY_S,
    delay_applies: delayApplies(def),
    sections,
    staged_available: true,
    staged: st.staged.map((s) => ({ id: s.id, path: s.path, op: s.op, value: s.value, old: s.old, login: MOCK_IDENTITY.login, action_id: s.actionId, created_at: iso(s.created), due_at: iso(s.due), remaining_s: Math.max(0, Math.ceil((s.due - now) / 1000)) })),
    recovery: st.recovery,
    cli_only: CLI_ONLY,
  };
}

function secretsView(def: ProfileDef, st: State, now: number) {
  const up = def.daemonRunning && now >= st.restartUntil;
  const required = REQUIRED[def.name] ?? [];
  return {
    daemon: up ? "up" : "down",
    restart_required: up ? st.envChanged : null,
    items: KNOWN_SECRETS.map((k) => {
      const s = st.secrets.get(k.name);
      return { name: k.name, set: up ? (s?.set ?? false) : null, changed_at: s?.changedAt ?? null, required: up ? required.includes(k.name) : null, features: k.features, format: k.format };
    }),
  };
}

export function read(def: ProfileDef, rest: string): MockResponse | null {
  if (rest !== "settings" && rest !== "secrets") return null;
  const st = stateOf(def);
  const now = Date.now();
  applyDue(def, st, now);
  return ok(rest === "settings" ? settingsView(def, st, now) : secretsView(def, st, now));
}

export const audit = (profile: string): AuditEvent[] => states.get(profile)?.audit ?? [];

/** Ids of the pending staged loosenings (U5 demote reports them, review M2). */
export const stagedIds = (profile: string): string[] => (states.get(profile)?.staged ?? []).map((s) => s.id);

const refusedMsg = (actionId: string, code: string, message: string): ActionOut => err(409, "refused", { action_id: actionId, result_code: code, message });

export function run(req: ActionReq, def: ProfileDef, id: string): ActionOut | null {
  const st = stateOf(def);
  applyDue(def, st, Date.now());
  switch (req.name) {
    case "settings-apply":
      return apply(req, def, st, id);
    case "settings-cancel":
      return cancel(req, def, st, id);
    case "secret-set":
    case "secret-unset":
      return secret(req, def, st, id);
    case "daemon-restart":
      return restart(req, def, st, id);
    default:
      return null;
  }
}

interface Row {
  path: string;
  label: string;
  old: FieldValue;
  new: FieldValue;
  direction: string;
  applied: string;
  staged_id: string | null;
  due_at: string | null;
  added: string[] | null;
  removed: string[] | null;
}

function parseChanges(req: ActionReq, def: ProfileDef): { field: SettingsField; value: FieldValue }[] | ActionOut {
  const raw = req.body.changes;
  if (typeof req.body.base_hash !== "string" || !/^[0-9a-f]{64}$/.test(req.body.base_hash)) return err(400, "bad_request", { message: "base_hash must be 64 hex" });
  if (!Array.isArray(raw) || raw.length < 1 || raw.length > 32) return err(400, "bad_request", { message: "changes must have 1..32 items" });
  const byPath = new Map(fieldsOf(def).map((f) => [f.path, f]));
  const seen = new Set<string>();
  const out: { field: SettingsField; value: FieldValue }[] = [];
  for (const c of raw as unknown[]) {
    if (typeof c !== "object" || c === null || Object.keys(c).some((k) => k !== "path" && k !== "value")) return err(400, "bad_request", { message: "change must be {path, value}" });
    const { path, value } = c as { path: unknown; value: unknown };
    const field = typeof path === "string" ? byPath.get(path) : undefined;
    if (!field || seen.has(field.path)) return err(400, "bad_request", { message: `not editable: ${String(path)}` });
    if (!typeOk(field, value)) return err(400, "bad_request", { message: `${field.path}: wrong value type` });
    seen.add(field.path);
    out.push({ field, value: value as FieldValue });
  }
  return out;
}

function apply(req: ActionReq, def: ProfileDef, st: State, id: string): ActionOut {
  const parsed = parseChanges(req, def);
  if (!Array.isArray(parsed)) return parsed;
  const oldFile = fileHash(def, st);
  if (req.body.base_hash !== oldFile) return refusedMsg(id, "stale_base", "config.yaml changed since you loaded it; reload settings");
  const now = Date.now();
  const live = delayApplies(def);
  const current = (f: SettingsField) => ({ ...f, value: st.values.get(f.path) ?? f.value });
  const rows: Row[] = [];
  const immediate = new Map(st.values);
  const stage: Staged[] = [];
  for (const { field: f0, value } of parsed) {
    const field = current(f0);
    if (!inRange(field, value)) return refusedMsg(id, "config_invalid", `${field.path}: must be between ${field.min ?? "-"} and ${field.max ?? "-"}`);
    const base = { path: field.path, label: field.label, old: field.value, staged_id: null, due_at: null, added: null, removed: null };
    const limited = field.limit_kind !== "none";
    if (field.kind === "symbols") {
      const before = Array.isArray(field.value) ? field.value : [];
      const after = value as string[];
      const removed = before.filter((x) => !after.includes(x));
      const added = after.filter((x) => !before.includes(x));
      if (removed.length > 0) {
        immediate.set(field.path, before.filter((x) => after.includes(x)));
        rows.push({ ...base, new: before.filter((x) => after.includes(x)), direction: "tightens", applied: "now", removed });
      }
      if (added.length > 0) {
        if (live) stage.push({ id: `st-${nextHex()}`, path: field.path, op: "allowlist_add", value: added, old: field.value, actionId: id, created: now, due: now + DELAY_S * 1000 });
        else immediate.set(field.path, after);
        rows.push({ ...base, new: after, direction: "loosens", applied: live ? "staged" : "now", added });
      }
      continue;
    }
    const direction = directionOf(field, value);
    if (direction === "unchanged") {
      rows.push({ ...base, new: value, direction, applied: "unchanged" });
      continue;
    }
    if (direction === "loosens" && live && limited) {
      stage.push({ id: `st-${nextHex()}`, path: field.path, op: "set", value, old: field.value, actionId: id, created: now, due: now + DELAY_S * 1000 });
      rows.push({ ...base, new: value, direction, applied: "staged" });
    } else {
      immediate.set(field.path, value);
      rows.push({ ...base, new: value, direction, applied: "now" });
    }
  }
  const num = (p: string) => Number(immediate.get(p) ?? "0");
  if (num("risk.daily_loss_pct") < num("risk.max_risk_per_trade_pct")) return refusedMsg(id, "config_invalid", "risk.daily_loss_pct: daily loss must be >= per-trade loss");
  const stagedRows = stage.map((s) => ({ ...s }));
  const rowsOut = rows.map((r) => {
    const s = r.applied === "staged" ? stagedRows.find((x) => x.path === r.path) : undefined;
    return s ? { ...r, staged_id: s.id, due_at: iso(s.due) } : r;
  });
  const written = rows.some((r) => r.applied === "now");
  const oldConfig = configHash(def, st);
  const tightened = new Set(rows.filter((r) => r.direction === "tightens").map((r) => r.path));
  // A new stage of a path replaces its older stage (clock restarts); a tightening drops it.
  st.staged = [...st.staged.filter((s) => !stage.some((n) => n.path === s.path) && !tightened.has(s.path)), ...stage];
  if (written) {
    st.values = immediate;
    for (const r of rows) if (r.applied === "now") st.inFile.add(r.path);
    st.version += 1;
  }
  const backup = written ? `config.yaml.${iso(now).replace(/[-:]/g, "").replace(/\.\d+/, "")}` : null;
  if (written) addAudit(st, def.name, "settings_applied", id, { paths: rows.filter((r) => r.applied === "now").map((r) => r.path), old_file_hash: oldFile, new_file_hash: fileHash(def, st), old_config_hash: oldConfig, new_config_hash: configHash(def, st), backup });
  if (stage.length > 0) addAudit(st, def.name, "settings_staged", id, { paths: stage.map((s) => s.path) });
  const code = written && stage.length > 0 ? "applied_and_staged" : written ? "applied" : stage.length > 0 ? "staged" : "no_change";
  return done(id, code, {
    written,
    old_file_hash: oldFile,
    new_file_hash: fileHash(def, st),
    old_config_hash: oldConfig,
    new_config_hash: configHash(def, st),
    backup,
    comments_preserved: false,
    restart_required: written,
    changes: rowsOut,
    staged: stage.map((s) => s.id),
  });
}

function cancel(req: ActionReq, def: ProfileDef, st: State, id: string): ActionOut {
  const sid = req.body.staged_id;
  if (typeof sid !== "string" || !STAGED_ID.test(sid)) return err(400, "bad_request", { message: "staged_id" });
  const row = st.staged.find((s) => s.id === sid);
  if (!row) return refusedMsg(id, "not_staged", "already applied, cancelled or unknown");
  st.staged = st.staged.filter((s) => s.id !== sid);
  addAudit(st, def.name, "settings_staged_cancelled", id, { paths: [row.path] });
  return done(id, "cancelled", { staged_id: sid, path: row.path });
}

function secret(req: ActionReq, def: ProfileDef, st: State, id: string): ActionOut {
  const name = req.body.name;
  const known = KNOWN_SECRETS.find((k) => k.name === name);
  if (!known) return err(400, "bad_request", { message: "unknown secret name" });
  const now = iso(Date.now());
  if (req.name === "secret-set") {
    const value = req.body.value;
    if (typeof value !== "string") return err(400, "bad_request", { message: "value must be a string" });
    if (delayApplies(def) && known.features.some((f) => f.startsWith("venue_") || f === "solana_rpc")) return refusedMsg(id, "venue_key_live_cli_only", "venue keys cannot be set from the web in live/live_micro; use the CLI");
    const broken = secretRuleBroken(known.name, known.format, value);
    if (broken) return err(400, "bad_secret_format", { message: broken });
    st.secrets = new Map(st.secrets).set(known.name, { set: true, changedAt: now });
    st.envChanged = true;
    addAudit(st, def.name, "secret_set", id, { secret: known.name });
    return done(id, "secret_set", { name: known.name, set: true, changed_at: now, restart_required: true });
  }
  if (!st.secrets.get(known.name)?.set) return done(id, "not_set", { name: known.name, set: false, changed_at: st.secrets.get(known.name)?.changedAt ?? null, restart_required: false });
  st.secrets = new Map(st.secrets).set(known.name, { set: false, changedAt: now });
  st.envChanged = true;
  addAudit(st, def.name, "secret_unset", id, { secret: known.name });
  return done(id, "secret_unset", { name: known.name, set: false, changed_at: now, restart_required: true });
}

function restart(req: ActionReq, def: ProfileDef, st: State, id: string): ActionOut {
  const now = Date.now();
  // Mock only: pretend the daemon was started from a shell (no systemd INVOCATION_ID).
  if (req.cookies.taos_mock_unsupervised) return refusedMsg(id, "not_supervised", "the daemon is not running under systemd; restart it from a shell");
  if (now < st.restartUntil) return refusedMsg(id, "restart_pending", "a restart is already pending");
  const missing = (REQUIRED[def.name] ?? []).filter((n) => !st.secrets.get(n)?.set);
  if (missing.length > 0) return refusedMsg(id, "secrets_invalid", `missing required secrets: ${missing.join(", ")}`);
  const hash = configHash(def, st);
  st.restartUntil = now + RESTART_MS;
  st.runningHash = hash;
  st.startedAt = now + RESTART_MS;
  st.envChanged = false;
  promotion.restartedU5(def.name);
  addAudit(st, def.name, "daemon_restart", id, { new_config_hash: hash });
  return done(id, "restarting", { exit_code: 75, restart_in_s: 1, config_hash: hash, supervised: true });
}
