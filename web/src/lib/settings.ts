/**
 * U4a settings editing, pure and unit-tested: parse what the operator typed per field kind,
 * classify each change against the FILE's value (same directions as the server, §1), build the
 * `settings-apply` patch, and group the review diff into tighten / loosen / neutral.
 *
 * The server classifies again and is the authority; this only lets the review say up front what
 * will be written now and what will be staged for 30 minutes.
 */
import Big from "big.js";
import type { Change, FieldValue, Settings, SettingsField } from "../api/typesU4";
import { isDecimal } from "./decimal";

/** What an input holds: text for scalar kinds, a boolean for `bool`, a list for `symbols`. */
export type DraftValue = string | boolean | string[];
export type Draft = Readonly<Record<string, DraftValue>>;

export type ParseError = "format" | "min" | "max" | "choice" | "duplicate" | "too_many";
export type Parsed = { ok: true; value: FieldValue } | { ok: false; error: ParseError };

export const MAX_SYMBOLS = 50;
export const MAX_CHANGES = 32;
const INT_RE = /^-?\d+$/;
const TIME_RE = /^([01]\d|2[0-3]):[0-5]\d$/;
const SYMBOL_RE = /^[A-Z0-9]{1,20}\/[A-Z0-9]{1,20}(:[A-Z0-9]{1,20})?$/;

function inRange(n: Big, field: SettingsField): ParseError | null {
  if (field.min !== null && isDecimal(field.min) && n.lt(field.min)) return "min";
  if (field.max !== null && isDecimal(field.max) && n.gt(field.max)) return "max";
  return null;
}

/** Splits a typed symbol list ("BTC/USDT, eth/usdt") into upper-case symbols. */
export function splitSymbols(text: string): string[] {
  return text
    .split(/[\s,]+/)
    .map((x) => x.trim().toUpperCase())
    .filter(Boolean);
}

function parseSymbols(list: readonly string[]): Parsed {
  if (list.length > MAX_SYMBOLS) return { ok: false, error: "too_many" };
  if (list.some((x) => !SYMBOL_RE.test(x))) return { ok: false, error: "format" };
  if (new Set(list).size !== list.length) return { ok: false, error: "duplicate" };
  return { ok: true, value: [...list] };
}

/** Parses an input into the API value type of its field: decimals stay strings, ints are ints. */
export function parseInput(field: SettingsField, raw: DraftValue): Parsed {
  switch (field.kind) {
    case "bool":
      return typeof raw === "boolean" ? { ok: true, value: raw } : { ok: false, error: "format" };
    case "symbols":
      return parseSymbols(Array.isArray(raw) ? raw : splitSymbols(String(raw)));
    case "decimal": {
      const t = String(raw).trim();
      if (!isDecimal(t)) return { ok: false, error: "format" };
      const err = inRange(new Big(t), field);
      return err ? { ok: false, error: err } : { ok: true, value: new Big(t).toFixed() };
    }
    case "int": {
      const t = String(raw).trim();
      if (!INT_RE.test(t) || !Number.isSafeInteger(Number(t))) return { ok: false, error: "format" };
      const err = inRange(new Big(t), field);
      return err ? { ok: false, error: err } : { ok: true, value: Number(t) };
    }
    case "enum": {
      const t = String(raw);
      return field.choices?.includes(t) ? { ok: true, value: t } : { ok: false, error: "choice" };
    }
    case "time": {
      const t = String(raw).trim();
      return TIME_RE.test(t) ? { ok: true, value: t } : { ok: false, error: "format" };
    }
    default:
      return { ok: false, error: "format" };
  }
}

/** What the input of a field starts with (its current file value). */
export function draftOf(field: SettingsField): DraftValue {
  if (field.kind === "bool") return field.value === true;
  if (field.kind === "symbols") return Array.isArray(field.value) ? field.value : [];
  return field.value === null || field.value === undefined ? "" : String(field.value);
}

/** Equal values for this field: decimals numerically, symbol lists as sets. */
export function sameValue(field: SettingsField, a: FieldValue, b: FieldValue): boolean {
  if (field.kind === "decimal" && typeof a === "string" && typeof b === "string" && isDecimal(a) && isDecimal(b)) return new Big(a).eq(b);
  if (field.kind === "symbols" && Array.isArray(a) && Array.isArray(b)) return a.length === b.length && a.every((x) => b.includes(x));
  return a === b;
}

export type ChangeDirection = "tightens" | "loosens" | "neutral";

export interface DiffRow {
  path: string;
  field: SettingsField;
  direction: ChangeDirection;
  old: FieldValue;
  new: FieldValue;
  added: string[] | null;
  removed: string[] | null;
  /** Loosening in live/live_micro of a risk/budget limit: staged 30 minutes, not written now. */
  staged: boolean;
}

function cmpDirection(field: SettingsField, oldV: FieldValue, newV: FieldValue): ChangeDirection {
  if (field.direction === "false_loosens") return newV === false ? "loosens" : "tightens";
  // A1 `autopilot.enabled`: switching ON hands decisions to the LLM, so true loosens.
  if (field.direction === "true_loosens") return newV === true ? "loosens" : "tightens";
  if (field.direction === "order_loosens") {
    // A later entry of `choices` loosens (notify level: all < trades < errors < none).
    const order = field.choices ?? [];
    const a = order.indexOf(String(oldV));
    const b = order.indexOf(String(newV));
    return a < 0 || b < 0 ? "neutral" : b > a ? "loosens" : "tightens";
  }
  const a = typeof oldV === "number" ? new Big(oldV) : isDecimal(oldV) ? new Big(oldV) : null;
  const b = typeof newV === "number" ? new Big(newV) : isDecimal(newV) ? new Big(newV) : null;
  if (a === null || b === null) return "neutral";
  const up = b.gt(a);
  if (field.direction === "higher_loosens") return up ? "loosens" : "tightens";
  if (field.direction === "lower_loosens") return up ? "tightens" : "loosens";
  return "neutral";
}

/** Diff rows of one changed field (an allowlist change with both parts gives two rows). */
export function classify(field: SettingsField, newV: FieldValue, delayApplies: boolean): DiffRow[] {
  const oldV = field.value;
  if (sameValue(field, oldV, newV)) return [];
  // Every limit kind except `none` is delayed (risk, budget, monitoring; review M2/L1).
  const limited = field.limit_kind !== "none";
  const row = (direction: ChangeDirection, extra: Partial<DiffRow> = {}): DiffRow => ({
    path: field.path,
    field,
    direction,
    old: oldV,
    new: newV,
    added: null,
    removed: null,
    staged: delayApplies && limited && direction === "loosens",
    ...extra,
  });
  if (field.kind === "symbols") {
    const before = Array.isArray(oldV) ? oldV : [];
    const after = Array.isArray(newV) ? newV : [];
    const removed = before.filter((x) => !after.includes(x));
    const added = after.filter((x) => !before.includes(x));
    const rows: DiffRow[] = [];
    if (removed.length > 0) rows.push(row("tightens", { removed, staged: false }));
    if (added.length > 0) rows.push(row("loosens", { added }));
    return rows;
  }
  if (field.direction === "neutral") return [row("neutral")];
  return [row(cmpDirection(field, oldV, newV))];
}

export function allFields(settings: Pick<Settings, "sections">): SettingsField[] {
  return settings.sections.flatMap((s) => s.fields);
}

export interface Patch {
  changes: Change[];
  rows: DiffRow[];
  /** Fields whose input does not parse (path → reason): the review stays closed. */
  invalid: Readonly<Record<string, ParseError>>;
}

/**
 * The `settings-apply` body from the drafts. Only fields whose parsed value differs from the
 * file are sent; a draft equal to the file (e.g. after a reload) drops out by itself.
 */
export function buildPatch(settings: Pick<Settings, "sections" | "delay_applies">, draft: Draft): Patch {
  const changes: Change[] = [];
  const rows: DiffRow[] = [];
  const invalid: Record<string, ParseError> = {};
  for (const field of allFields(settings)) {
    if (!(field.path in draft)) continue;
    const parsed = parseInput(field, draft[field.path] as DraftValue);
    if (!parsed.ok) {
      invalid[field.path] = parsed.error;
      continue;
    }
    const fieldRows = classify(field, parsed.value, settings.delay_applies);
    if (fieldRows.length === 0) continue;
    changes.push({ path: field.path, value: parsed.value });
    rows.push(...fieldRows);
  }
  return { changes, rows, invalid };
}

export interface GroupedDiff {
  tightens: DiffRow[];
  loosens: DiffRow[];
  neutral: DiffRow[];
}

export function groupDiff(rows: readonly DiffRow[]): GroupedDiff {
  return {
    tightens: rows.filter((r) => r.direction === "tightens"),
    loosens: rows.filter((r) => r.direction === "loosens"),
    neutral: rows.filter((r) => r.direction === "neutral"),
  };
}

/** Drafts minus the paths whose input now equals the (reloaded) file value. */
export function pruneDraft(settings: Pick<Settings, "sections">, draft: Draft): Draft {
  const byPath = new Map(allFields(settings).map((f) => [f.path, f]));
  return Object.fromEntries(
    Object.entries(draft).filter(([path, raw]) => {
      const field = byPath.get(path);
      if (!field) return false;
      const parsed = parseInput(field, raw);
      return !parsed.ok || !sameValue(field, field.value, parsed.value);
    }),
  );
}

/** A field value as text for the diff and the "file" column. */
export function valueText(v: FieldValue): string {
  if (v === null || v === undefined) return "-";
  if (Array.isArray(v)) return v.length > 0 ? v.join(", ") : "(kosong)";
  if (typeof v === "boolean") return v ? "ya" : "tidak";
  return String(v);
}
