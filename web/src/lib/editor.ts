/**
 * Pure helpers of the strategy editor (U4b): validation errors per line for the gutter, the
 * unified diff of `GET strategies/{name}/diff` as rows (unified and side-by-side), names.
 */
import type { ValidateError } from "../api/typesU4";

/** Strategy folder names (server: `[a-z0-9][a-z0-9-]{0,63}`). */
export const STRATEGY_NAME = /^[a-z0-9][a-z0-9-]{0,63}$/;

export function validStrategyName(name: string): boolean {
  return STRATEGY_NAME.test(name);
}

/** Lines of a text as the gutter numbers them (a trailing newline does not add a line). */
export function lineCount(text: string): number {
  if (text.length === 0) return 1;
  const n = text.split("\n").length;
  return text.endsWith("\n") ? n - 1 : n;
}

/** Errors grouped by 1-based line; errors without a line (or past the end) go to `general`. */
export function errorsByLine(errors: readonly ValidateError[], lines: number): { byLine: ReadonlyMap<number, ValidateError[]>; general: ValidateError[] } {
  const byLine = new Map<number, ValidateError[]>();
  const general: ValidateError[] = [];
  for (const e of errors) {
    if (e.line === null || !Number.isInteger(e.line) || e.line < 1 || e.line > lines) {
      general.push(e);
      continue;
    }
    byLine.set(e.line, [...(byLine.get(e.line) ?? []), e]);
  }
  return { byLine, general };
}

/** UTF-8 size, as the server counts the 20 000 byte limit. */
export function utf8Bytes(text: string): number {
  return new TextEncoder().encode(text).length;
}

export const MAX_SKILL_BYTES = 20_000;

export type DiffKind = "hunk" | "ctx" | "add" | "del" | "meta";

export interface DiffRow {
  kind: DiffKind;
  text: string;
  /** Line numbers in the old/new text (null where the row has none). */
  oldNo: number | null;
  newNo: number | null;
}

const HUNK = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/;

/** Unified diff text (`--- a`, `+++ b`, `@@ -l,s +l,s @@`, ` `/`+`/`-` lines) to numbered rows. */
export function parseUnifiedDiff(diff: string): DiffRow[] {
  const rows: DiffRow[] = [];
  let oldNo = 0;
  let newNo = 0;
  for (const line of diff.split("\n")) {
    if (line === "") continue;
    if (line.startsWith("--- ") || line.startsWith("+++ ")) {
      rows.push({ kind: "meta", text: line, oldNo: null, newNo: null });
      continue;
    }
    const h = HUNK.exec(line);
    if (h) {
      oldNo = Number(h[1]);
      newNo = Number(h[3]);
      rows.push({ kind: "hunk", text: line, oldNo: null, newNo: null });
      continue;
    }
    const mark = line[0];
    const text = line.slice(1);
    if (mark === "+") rows.push({ kind: "add", text, oldNo: null, newNo: newNo++ });
    else if (mark === "-") rows.push({ kind: "del", text, oldNo: oldNo++, newNo: null });
    else if (mark === "\\") rows.push({ kind: "meta", text: line, oldNo: null, newNo: null });
    else rows.push({ kind: "ctx", text, oldNo: oldNo++, newNo: newNo++ });
  }
  return rows;
}

export interface SidePair {
  kind: "hunk" | "row";
  left: DiffRow | null;
  right: DiffRow | null;
  hunk?: string;
}

/**
 * Side by side: context on both sides; within a change block, deletions pair with additions in
 * order and the longer side gets empty cells. Header lines are dropped (the pane says from/to).
 */
export function sideBySide(rows: readonly DiffRow[]): SidePair[] {
  const out: SidePair[] = [];
  let dels: DiffRow[] = [];
  let adds: DiffRow[] = [];
  const flush = () => {
    const n = Math.max(dels.length, adds.length);
    for (let i = 0; i < n; i += 1) out.push({ kind: "row", left: dels[i] ?? null, right: adds[i] ?? null });
    dels = [];
    adds = [];
  };
  for (const r of rows) {
    if (r.kind === "del") dels = [...dels, r];
    else if (r.kind === "add") adds = [...adds, r];
    else {
      flush();
      if (r.kind === "hunk") out.push({ kind: "hunk", left: null, right: null, hunk: r.text });
      else if (r.kind === "ctx") out.push({ kind: "row", left: r, right: r });
    }
  }
  flush();
  return out;
}

/** First 12 hex characters, as the audit shows sha256 prefixes. */
export type Binding = "ok" | "empty" | "stale" | "no_dry_run";

/**
 * Activation sends a sha256; the dialog shows a text and a dry-run. All three must be the same
 * content: the shown text's own sha (from the server, fetched fresh) and the dry-run's sha must
 * equal the sha sent, else the operator would confirm one text and activate another.
 */
export function activationBinding(a: { sendSha: string; textSha: string; validationSha: string | null }): Binding {
  if (!a.sendSha) return "empty";
  if (a.validationSha === null) return "no_dry_run";
  return a.textSha === a.sendSha && a.validationSha === a.sendSha ? "ok" : "stale";
}

export const shortSha =(sha: string | null | undefined): string => (sha ? sha.slice(0, 12) : "-");
