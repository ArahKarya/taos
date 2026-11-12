/**
 * Confirmation specs of the U4b actions. The dialog states what changes on disk and what runs;
 * activation shows the exact text with its sha256 and the dry-run of that very text.
 */
import type { ActionSpec, Fact } from "../../../actions/spec";
import type { ApiError } from "../../../api/client";
import { apiU4 } from "../../../api/endpointsU4";
import { strategyInvalidate } from "../../../api/queriesU4strategy";
import type { Mode } from "../../../api/types";
import type { ActionResult } from "../../../api/typesU3";
import type { Validation } from "../../../api/typesU4";
import { fmt } from "../../../i18n";
import { u3 } from "../../../i18n/u3";
import { u4s } from "../../../i18n/u4strategy";
import { shortSha } from "../../../lib/editor";
import { ValidationResult } from "./ValidationPanel";

export interface Ctx {
  profile: string;
  name: string;
  mode: Mode | null;
  status: string | null;
}

function facts(c: Ctx, extra: Fact[] = []): Fact[] {
  return [
    { label: u3.dialog.profile, value: c.profile },
    { label: u3.dialog.mode, value: (c.mode ?? "?").toUpperCase(), tone: c.mode === "live" ? "danger" : c.mode === "live_micro" ? "warn" : undefined },
    { label: u3.dialog.strategy, value: `${c.name} · ${c.status ?? "?"}` },
    ...extra,
  ];
}

const str = (r: ActionResult, k: string) => (typeof r.result[k] === "string" ? (r.result[k] as string) : "");
const num = (r: ActionResult, k: string) => (typeof r.result[k] === "number" ? (r.result[k] as number) : "?");

export interface SaveArgs {
  content: string;
  baseSha: string;
  staged: boolean;
  validation: Validation | null;
  held: string | null;
  onDone: (r: ActionResult) => void;
  onFail: (e: ApiError) => void;
}

export function saveSpec(c: Ctx, a: SaveArgs): ActionSpec {
  const bytes = new TextEncoder().encode(a.content).length;
  return {
    kind: "strategy-save",
    profile: c.profile,
    mode: c.mode,
    title: fmt(u4s.dialog.saveTitle, { name: c.name }),
    effect: a.staged ? u4s.dialog.saveStaged : fmt(u4s.dialog.saveFile, { name: c.name }),
    facts: facts(c, [
      { label: u4s.dialog.base, value: `${shortSha(a.baseSha)}…` },
      { label: u4s.dialog.size, value: `${bytes} B` },
      ...(a.staged ? [{ label: u4s.dialog.version, value: u4s.validation.saveMode.staged ?? "staged", tone: "warn" as const }] : []),
    ]),
    detail: a.validation ? <ValidationResult v={a.validation} /> : null,
    held: a.held,
    confirmLabel: u4s.actions.save,
    run: (x) => apiU4.strategySave(c.profile, c.name, a.content, a.baseSha, x),
    invalidate: strategyInvalidate(c.profile, c.name),
    describe: (r) => (
      <p className="m-0 text-muted">
        {r.result_code === "staged" ? fmt(u4s.outcome.staged, { id: num(r, "version_id"), sha: shortSha(str(r, "live_sha256")) }) : fmt(u4s.outcome.saved, { id: num(r, "version_id"), sha: shortSha(str(r, "sha256")) })}
        {r.result.review_invalidated === true ? <span className="block text-warn">{u4s.outcome.reviewInvalidated}</span> : null}
      </p>
    ),
    onDone: a.onDone,
    onFail: a.onFail,
  };
}

export interface ActivateArgs {
  text: string;
  sha: string;
  versionId: number | null;
  validation: Validation | null;
  onDone?: (r: ActionResult) => void;
}

export function activateSpec(c: Ctx, a: ActivateArgs): ActionSpec {
  const invalid = a.validation !== null && !a.validation.valid;
  return {
    kind: "strategy-activate",
    profile: c.profile,
    mode: c.mode,
    title: fmt(u4s.dialog.activateTitle, { name: c.name }),
    effect: fmt(u4s.dialog.activateEffect, { sha: shortSha(a.sha) }),
    facts: facts(c, [
      { label: "sha256", value: <span className="[overflow-wrap:anywhere]">{a.sha}</span> },
      { label: u4s.dialog.version, value: a.versionId === null ? u4s.versionsPane.live : `#${a.versionId}` },
    ]),
    detail: (
      <div className="flex flex-col gap-[0.25lh]">
        <span className="text-muted">── {u4s.dialog.exactText}</span>
        <pre className="exact-text" tabIndex={0} data-testid="exact-text" aria-label={u4s.dialog.exactText}>
          {a.text}
        </pre>
        <span className="text-muted">── {u4s.dialog.dryRun}</span>
        {a.validation ? <ValidationResult v={a.validation} /> : <p className="m-0 text-warn">{u4s.validation.unavailable}</p>}
      </div>
    ),
    held: invalid ? u4s.actions.invalidHold : null,
    confirmLabel: u4s.actions.activate,
    run: (x) => apiU4.strategyActivate(c.profile, c.name, a.sha, a.versionId, x),
    invalidate: strategyInvalidate(c.profile, c.name),
    describe: (r) => {
      const notes = Array.isArray(r.result.notes) ? (r.result.notes as unknown[]).filter((n): n is string => typeof n === "string") : [];
      return (
        <p className="m-0 text-warn">
          {u4s.outcome.restart}
          {notes.length ? <span className="block text-muted">{fmt(u4s.outcome.notes, { notes: notes.join("; ") })}</span> : null}
        </p>
      );
    },
    onDone: a.onDone,
  };
}

export function archiveSpec(c: Ctx): ActionSpec {
  return {
    kind: "strategy-archive",
    profile: c.profile,
    mode: c.mode,
    title: fmt(u4s.dialog.archiveTitle, { name: c.name }),
    effect: fmt(u4s.dialog.archiveEffect, { name: c.name }),
    facts: facts(c),
    confirmLabel: u4s.actions.archive,
    run: (x) => apiU4.strategyArchive(c.profile, c.name, x),
    invalidate: strategyInvalidate(c.profile, c.name),
  };
}

export function restoreSpec(c: Ctx, to: "watch" | "draft"): ActionSpec {
  return {
    kind: "strategy-restore",
    profile: c.profile,
    mode: c.mode,
    title: fmt(u4s.dialog.restoreTitle, { name: c.name, to }),
    effect: fmt(u4s.dialog.restoreEffect, { name: c.name, to }),
    facts: facts(c),
    rules: <p className="m-0 text-muted">{to === "watch" ? u4s.dialog.restoreWatch : u4s.dialog.restoreDraft}</p>,
    risk: to === "watch" ? "increase" : "neutral",
    confirmLabel: to === "watch" ? u4s.actions.restoreWatch : u4s.actions.restoreDraft,
    run: (x) => apiU4.strategyRestore(c.profile, c.name, to, x),
    invalidate: strategyInvalidate(c.profile, c.name),
  };
}

export function createSpec(c: Ctx, template: string, onDone: (r: ActionResult) => void): ActionSpec {
  return {
    kind: "strategy-create",
    profile: c.profile,
    mode: c.mode,
    title: fmt(u4s.dialog.createTitle, { name: c.name }),
    effect: fmt(u4s.dialog.createEffect, { name: c.name, template }),
    facts: facts({ ...c, status: "draft" }, [{ label: u4s.newPage.templates, value: template }]),
    confirmLabel: u4s.newPage.create,
    run: (x) => apiU4.strategyCreate(c.profile, c.name, template, x),
    invalidate: [["strategies", c.profile], ["u2", "audit", c.profile]],
    onDone,
  };
}
