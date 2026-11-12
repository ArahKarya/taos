/**
 * U4b strategy editor mock (docs/specs/U4-strategy-api.md, shapes from mock/fixtures/u4/strategy).
 * One in-memory `skills/` per profile with the edit rule of §1: draft = file save, active/watch =
 * staged version (file untouched until activate), archived = refused. All values invented.
 */
import type { Strategy } from "../src/api/types";
import type { AuditEvent } from "../src/api/typesU2";
import type { StrategyVersion } from "../src/api/typesU4";
import { PROFILES, type ProfileDef } from "./profiles";
import { iso } from "./rand";
import { fail, mockSha, ok, page, type MockResponse } from "./respond";
import { done, err, MOCK_IDENTITY, refused, type ActionOut, type ActionReq } from "./u3";
import { frontOf, skillText, TEMPLATES, unifiedDiff, validateText, withStatus } from "./u4strategyText";

interface Version extends StrategyVersion {
  content: string;
}

interface Skill {
  content: string;
  createdBy: string;
  reviewed: string | null;
  reviewedAt: string | null;
  /** Newest staged version not superseded by an activation. */
  staged: number | null;
  created: boolean;
  /** sha256 at the time of the latest web pause (U3 `file_changed`) and U4 writes since. */
  pausedSha: string | null;
  writesSincePause: boolean;
}

interface State {
  skills: Map<string, Skill>;
  versions: Map<string, Version[]>;
  nextId: number;
}

const NAME = /^[a-z0-9][a-z0-9-]{0,63}$/;
const HOUR = 3_600_000;
const states = new Map<string, State>();

const statusOfText = (text: string): string => frontOf(text)?.status ?? "active";

function initial(def: ProfileDef, now: number): State {
  const skills = new Map<string, Skill>();
  const versions = new Map<string, Version[]>();
  let id = 1;
  for (const name of def.strategies) {
    const status = name === "mean-revert" ? "draft" : "active";
    const content = skillText(name, status, def.symbols.map((s) => s.symbol), def.venues.map((v) => v.name));
    const sha = mockSha(content);
    const kind = status === "draft" ? "created" : "activated";
    skills.set(name, { content, createdBy: "operator", reviewed: status === "active" ? sha : null, reviewedAt: status === "active" ? iso(now - 9 * HOUR) : null, staged: null, created: false, pausedSha: null, writesSincePause: false });
    versions.set(name, [{ id: id++, sha256: sha, kind, status, bytes: content.length, login: MOCK_IDENTITY.login, action_id: null, base_sha256: null, created_at: iso(now - 30 * HOUR), live: true, reviewed: status === "active", content }]);
  }
  return { skills, versions, nextId: id };
}

function stateOf(profile: string): State | null {
  const def = PROFILES.find((p) => p.name === profile);
  if (!def) return null;
  let st = states.get(profile);
  if (!st) {
    st = initial(def, Date.now());
    states.set(profile, st);
  }
  return st;
}

export function reset(): void {
  states.clear();
}

export function statusOf(profile: string, name: string): string | null {
  const sk = stateOf(profile)?.skills.get(name);
  return sk ? statusOfText(sk.content) : null;
}

/** Views of versions: `live` / `reviewed` are computed against the file now. */
function versionView(sk: Skill, v: Version): StrategyVersion {
  const sha = mockSha(sk.content);
  const view: Partial<Version> = { ...v, live: v.sha256 === sha, reviewed: sk.reviewed === v.sha256 };
  delete view.content;
  return view as StrategyVersion;
}

function sourceOf(name: string, sk: Skill, versions: Version[]) {
  const sha = mockSha(sk.content);
  const status = statusOfText(sk.content);
  const staged = sk.staged === null ? null : (versions.find((v) => v.id === sk.staged) ?? null);
  const parsed = validateText(sk.content, name);
  return {
    name,
    status,
    created_by: sk.createdBy,
    version: frontOf(sk.content)?.version ?? null,
    sha256: sha,
    bytes: new TextEncoder().encode(sk.content).length,
    content: sk.content,
    too_large: false,
    redacted: false,
    parse_error: parsed.errors.some((e) => e.code === "frontmatter" || e.code === "yaml") ? (parsed.errors[0]?.message ?? null) : null,
    edit_mode: status === "draft" ? "file" : status === "archived" ? "refused" : "staged",
    edit_reason: status === "archived" ? "archived" : null,
    review: sk.reviewed ? { reviewed_at: sk.reviewedAt ?? iso(Date.now()), sha256_prefix: sk.reviewed.slice(0, 12), matches_file: sk.reviewed === sha } : null,
    review_required: sk.createdBy === "agent",
    staged: staged ? { version_id: staged.id, sha256: staged.sha256, created_at: staged.created_at, login: staged.login } : null,
  };
}

export function read(def: ProfileDef, rest: string, q: URLSearchParams): MockResponse | null {
  if (rest === "strategy-templates") return ok(TEMPLATES.map((t) => templateRow(def, t.name, t.description)), { limit: TEMPLATES.length, next_cursor: null });
  const m = /^strategies\/([^/]+)\/(source|versions|diff|versions\/(\d+))$/.exec(rest);
  if (!m?.[1]) return null;
  const st = stateOf(def.name) as State;
  const name = decodeURIComponent(m[1]);
  const sk = st.skills.get(name);
  if (!NAME.test(name) || !sk) return fail(404, "not_found", "not found");
  const versions = st.versions.get(name) ?? [];
  if (m[2] === "source") return ok(sourceOf(name, sk, versions));
  if (m[2] === "versions") return page([...versions].reverse().slice(0, 30).map((v) => versionView(sk, v)), q);
  if (m[3]) {
    const v = versions.find((x) => x.id === Number(m[3]));
    return v ? ok({ ...versionView(sk, v), content: v.content, redacted: false }) : fail(404, "not_found", "unknown version");
  }
  return diffRoute(sk, versions, q);
}

function textOf(sk: Skill, versions: Version[], ref: string): { ref: string; text: string } | null {
  if (ref === "live") return { ref, text: sk.content };
  const v = versions.find((x) => String(x.id) === ref);
  return v ? { ref, text: v.content } : null;
}

function diffRoute(sk: Skill, versions: Version[], q: URLSearchParams): MockResponse {
  const to = q.get("to");
  if (!to) return fail(400, "bad_request", "to is required");
  const a = textOf(sk, versions, q.get("from") ?? "live");
  const b = textOf(sk, versions, to);
  if (!a || !b) return fail(404, "not_found", "unknown version");
  const d = unifiedDiff(a.text, b.text, a.ref, b.ref);
  const side = (x: { ref: string; text: string }) => ({ ref: x.ref, sha256: mockSha(x.text), bytes: new TextEncoder().encode(x.text).length });
  return ok({ from: side(a), to: side(b), identical: a.text === b.text, added: d.added, removed: d.removed, diff: d.diff, truncated: false });
}

function templateText(def: ProfileDef, template: string, name: string): string {
  const base = skillText(template.startsWith("mean") ? "mean-revert" : "ema-trend", "draft", def.symbols.map((s) => s.symbol), def.venues.map((v) => v.name));
  return base.replace(/^name: .*$/m, `name: ${name}`).replace(/^# .*$/m, `# ${name}`).replace(/^pinned: .*$/m, "pinned: false");
}

function templateRow(def: ProfileDef, name: string, description: string) {
  const text = templateText(def, name, name);
  return { name, description, sha256: mockSha(text), bytes: text.length };
}

export function validate(def: ProfileDef, body: Record<string, unknown>): MockResponse | null {
  if (Object.keys(body).some((k) => k !== "content" && k !== "name")) return fail(400, "bad_request", "unknown key");
  const content = body.content;
  const name = typeof body.name === "string" ? body.name : null;
  if (typeof content !== "string") return fail(400, "bad_request", "content must be a string");
  if (name !== null && !NAME.test(name)) return fail(400, "bad_request", "bad name");
  const r = validateText(content, name);
  const sk = name ? stateOf(def.name)?.skills.get(name) : undefined;
  const status = sk ? statusOfText(sk.content) : null;
  const save = name === null ? null : !sk ? { mode: "new", reason: null } : status === "draft" ? { mode: "file", reason: null } : status === "archived" ? { mode: "refused", reason: "archived" } : { mode: "staged", reason: null };
  const parsed = r.front?.name ? { name: r.front.name, status: r.front.status ?? "active", created_by: r.front.created_by, version: r.front.version } : null;
  return ok({ valid: r.errors.length === 0, sha256: mockSha(content), bytes: new TextEncoder().encode(content).length, errors: r.errors, notes: r.notes, parsed, save });
}

// ---------- actions ----------

function addVersion(st: State, name: string, sk: Skill, kind: string, content: string, actionId: string, base: string | null): Version {
  const list = st.versions.get(name) ?? [];
  const known = list.some((v) => v.sha256 === mockSha(sk.content));
  // The file content found before the first web write that replaces it (CLI/agent edits).
  const baseline: Version[] = known || kind === "staged" || kind === "created" ? [] : [{ id: st.nextId++, sha256: mockSha(sk.content), kind: "baseline", status: statusOfText(sk.content), bytes: sk.content.length, login: null, action_id: null, base_sha256: null, created_at: iso(Date.now()), live: false, reviewed: false, content: sk.content }];
  const v: Version = { id: st.nextId++, sha256: mockSha(content), kind, status: statusOfText(content), bytes: new TextEncoder().encode(content).length, login: MOCK_IDENTITY.login, action_id: actionId, base_sha256: base, created_at: iso(Date.now()), live: false, reviewed: false, content };
  st.versions.set(name, [...list, ...baseline, v].slice(-30));
  return v;
}

const CHANGES: Record<string, (st: State, req: ActionReq, def: ProfileDef, id: string) => ActionOut> = {
  "strategy-save": save,
  "strategy-create": create,
  "strategy-activate": activate,
  "strategy-archive": archive,
  "strategy-restore": restore,
};

export function run(req: ActionReq, def: ProfileDef, id: string): ActionOut | null {
  const fn = CHANGES[req.name];
  if (!fn) return null;
  return fn(stateOf(def.name) as State, req, def, id);
}

function target(st: State, req: ActionReq, id: string): { name: string; sk: Skill } | ActionOut {
  const name = req.body.strategy;
  if (typeof name !== "string" || !NAME.test(name)) return err(400, "bad_request");
  const sk = st.skills.get(name);
  return sk ? { name, sk } : refused(id, "unknown_strategy");
}

const isOut = (x: unknown): x is ActionOut => typeof x === "object" && x !== null && "status" in x;

function put(st: State, name: string, sk: Skill): void {
  st.skills = new Map(st.skills).set(name, sk);
}

function save(st: State, req: ActionReq, _def: ProfileDef, id: string): ActionOut {
  const t = target(st, req, id);
  if (isOut(t)) return t;
  const { name, sk } = t;
  const content = req.body.content;
  if (typeof content !== "string" || typeof req.body.base_sha256 !== "string") return err(400, "bad_request");
  const status = statusOfText(sk.content);
  if (status === "archived") return refused(id, "archived");
  if (req.body.base_sha256 !== mockSha(sk.content)) return refused(id, "base_changed");
  if (new TextEncoder().encode(content).length > 20_000) return refused(id, "too_large");
  if (/sk-ant-|ghp_[A-Za-z0-9]{20}/.test(content)) return refused(id, "contains_secret");
  const r = validateText(content, name);
  if (r.errors.length > 0) return { status: 409, error: { code: "refused", message: r.errors[0]?.message ?? "invalid", action_id: id, result_code: "invalid_strategy" } };
  if ((r.front?.status ?? "active") !== status) return refused(id, "status_changed");
  if ((r.front?.created_by ?? null) !== sk.createdBy) return refused(id, "created_by_changed");
  const staged = status !== "draft";
  const v = addVersion(st, name, sk, staged ? "staged" : "saved", content, id, mockSha(sk.content));
  const invalidated = !staged && sk.createdBy === "agent" && sk.reviewed !== null;
  put(st, name, staged ? { ...sk, staged: v.id, writesSincePause: true } : { ...sk, content, writesSincePause: true });
  const live = staged ? mockSha(sk.content) : v.sha256;
  return done(id, staged ? "staged" : "saved", { strategy: name, mode: staged ? "staged" : "file", sha256: v.sha256, version_id: v.id, status, live_sha256: live, review_invalidated: invalidated });
}

function create(st: State, req: ActionReq, def: ProfileDef, id: string): ActionOut {
  const name = req.body.strategy;
  const template = req.body.template;
  if (typeof name !== "string" || !NAME.test(name) || typeof template !== "string") return err(400, "bad_request");
  if (st.skills.has(name)) return refused(id, "exists");
  if (!TEMPLATES.some((t) => t.name === template)) return refused(id, "unknown_template");
  const content = templateText(def, template, name);
  const sk: Skill = { content, createdBy: "operator", reviewed: null, reviewedAt: null, staged: null, created: true, pausedSha: null, writesSincePause: false };
  put(st, name, sk);
  const v = addVersion(st, name, sk, "created", content, id, null);
  return done(id, "created", { strategy: name, template, sha256: v.sha256, version_id: v.id, status: "draft" });
}

function activate(st: State, req: ActionReq, def: ProfileDef, id: string): ActionOut {
  const t = target(st, req, id);
  if (isOut(t)) return t;
  const { name, sk } = t;
  const vid = req.body.version_id;
  if (typeof req.body.sha256 !== "string" || (vid !== undefined && typeof vid !== "number")) return err(400, "bad_request");
  if (statusOfText(sk.content) === "archived") return refused(id, "archived");
  const version = vid === undefined ? null : (st.versions.get(name) ?? []).find((v) => v.id === vid);
  if (version === undefined) return refused(id, "unknown_version");
  const text = version ? version.content : sk.content;
  if (mockSha(text) !== req.body.sha256) return refused(id, "sha_mismatch");
  const r = validateText(text, name);
  if (r.errors.some((e) => e.code === "risk_overrides")) return refused(id, "overrides_loosen");
  if (r.errors.length > 0) return refused(id, "validation_failed");
  if (statusOfText(sk.content) === "active" && text === sk.content) return refused(id, "already_active");
  const before = statusOfText(sk.content);
  const content = withStatus(text, "active");
  const v = addVersion(st, name, sk, "activated", content, id, mockSha(sk.content));
  put(st, name, { ...sk, content, reviewed: v.sha256, reviewedAt: iso(Date.now()), staged: null, writesSincePause: true });
  const notes = def.mode !== "paper" && sk.createdBy === "agent" ? ["agent-made strategies run on paper only"] : [];
  return done(id, "activated", { strategy: name, sha256: v.sha256, version_id: v.id, status_before: before, status_after: "active", restart_required: true, notes });
}

function archive(st: State, req: ActionReq, _def: ProfileDef, id: string): ActionOut {
  const t = target(st, req, id);
  if (isOut(t)) return t;
  const { name, sk } = t;
  const before = statusOfText(sk.content);
  if (before === "archived") return refused(id, "already_archived");
  const content = withStatus(sk.content, "archived");
  const v = addVersion(st, name, sk, "archived", content, id, mockSha(sk.content));
  const keepReview = sk.reviewed === mockSha(sk.content) ? v.sha256 : sk.reviewed;
  put(st, name, { ...sk, content, reviewed: keepReview, staged: null, writesSincePause: true });
  return done(id, "archived", { strategy: name, status_before: before, status_after: "archived", sha256: v.sha256, version_id: v.id });
}

function restore(st: State, req: ActionReq, _def: ProfileDef, id: string): ActionOut {
  const t = target(st, req, id);
  if (isOut(t)) return t;
  const { name, sk } = t;
  const to = req.body.to;
  if (to !== "watch" && to !== "draft") return err(400, "bad_request");
  if (statusOfText(sk.content) !== "archived") return refused(id, "not_archived");
  const content = withStatus(sk.content, to);
  const v = addVersion(st, name, sk, "restored", content, id, mockSha(sk.content));
  const keepReview = sk.reviewed === mockSha(sk.content) ? v.sha256 : sk.reviewed;
  put(st, name, { ...sk, content, reviewed: keepReview, writesSincePause: true });
  return done(id, "restored", { strategy: name, status_before: "archived", status_after: to, sha256: v.sha256, version_id: v.id });
}

// ---------- U3 pause / unpause interplay ----------

/** U3 strategy-pause: active → watch (status line only), remembers the sha256 after the pause. */
export function pauseU4(profile: string, name: string): string | null {
  const st = stateOf(profile);
  const sk = st?.skills.get(name);
  if (!st || !sk) return null;
  const content = withStatus(sk.content, "watch");
  const sha = mockSha(content);
  const keepReview = sk.reviewed === mockSha(sk.content) ? sha : sk.reviewed;
  put(st, name, { ...sk, content, reviewed: keepReview, pausedSha: sha, writesSincePause: false });
  return sha;
}

/** U3 strategy-unpause: `not_paused` after a U4 write, `file_changed` when the file differs. */
export function unpauseU4(profile: string, name: string): { code: string | null; sha: string | null } {
  const st = stateOf(profile);
  const sk = st?.skills.get(name);
  if (!st || !sk) return { code: "not_paused", sha: null };
  if (sk.writesSincePause) return { code: "not_paused", sha: null };
  if (sk.pausedSha !== mockSha(sk.content)) return { code: "file_changed", sha: null };
  const content = withStatus(sk.content, "active");
  const sha = mockSha(content);
  const keepReview = sk.reviewed === mockSha(sk.content) ? sha : sk.reviewed;
  put(st, name, { ...sk, content, reviewed: keepReview, pausedSha: null });
  return { code: null, sha };
}

/** A shell/CLI edit of SKILL.md (no version row: the next web write records it as baseline). */
export function cliEdit(profile: string, name: string, content: string): void {
  const st = stateOf(profile);
  const sk = st?.skills.get(name);
  if (st && sk) put(st, name, { ...sk, content });
}

/** U3 backtest with `version_id`: the version must exist for that strategy. */
export function hasVersion(profile: string, name: string, id: number): boolean {
  return (stateOf(profile)?.versions.get(name) ?? []).some((v) => v.id === id);
}

// ---------- overlays ----------

const SUMMARY: Record<string, string> = { created: "strategy_created", saved: "strategy_saved", staged: "strategy_staged", activated: "strategy_version_activated", archived: "strategy_archived", restored: "strategy_restored" };

export function audit(profile: string): AuditEvent[] {
  const st = states.get(profile);
  if (!st) return [];
  return [...st.versions.entries()].flatMap(([name, list]) =>
    list
      .filter((v) => v.action_id !== null && SUMMARY[v.kind])
      .map((v) => ({
        id: `strategy_version:${v.id}`,
        at: v.created_at,
        kind: "strategy_version",
        summary_code: SUMMARY[v.kind] ?? "strategy_saved",
        actor: `web:${v.login ?? "?"}`,
        profile,
        venue: null,
        symbol: null,
        ref: { type: "strategy_version", id: String(v.id) },
        fields: { strategy: name, version_id: v.id, kind: v.kind, status: v.status, sha256_prefix: v.sha256.slice(0, 12), base_sha256_prefix: v.base_sha256 ? v.base_sha256.slice(0, 12) : null, action_id: v.action_id },
      })),
  );
}

export function listOverlay(profile: string, list: Strategy[]): Strategy[] {
  const st = stateOf(profile);
  if (!st) return list;
  const known = list.map((x) => ({ ...x, status: statusOf(profile, x.name) ?? x.status }));
  const template = list[0];
  const extra = [...st.skills.entries()]
    .filter(([name, sk]) => sk.created && !list.some((x) => x.name === name))
    .map(([name, sk]) => ({ ...(template as Strategy), name, version: "1.2.0", status: statusOfText(sk.content), timeframe: "4h", last_signal: null }));
  return [...known, ...extra];
}

/** Profile definition that also knows the strategies created from the web (for U2 detail). */
export function defWithCreated(def: ProfileDef): ProfileDef {
  const st = stateOf(def.name);
  const created = st ? [...st.skills.entries()].filter(([, sk]) => sk.created).map(([n]) => n) : [];
  return created.length ? { ...def, strategies: [...def.strategies, ...created.filter((n) => !def.strategies.includes(n))] } : def;
}
