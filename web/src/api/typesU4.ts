/**
 * U4 types: settings + API keys (docs/specs/U4-settings-api.md) and the strategy editor
 * (docs/specs/U4-strategy-api.md). Fixtures: tests/fixtures/ui_api/u4. Decimals stay strings.
 */
import type { Iso } from "./types";

// ---------- U4a settings ----------

export type FieldKind = "decimal" | "int" | "bool" | "enum" | "time" | "symbols";
export type Direction = "higher_loosens" | "lower_loosens" | "false_loosens" | "true_loosens" | "add_loosens" | "order_loosens" | "neutral";
export type LimitKind = "risk" | "budget" | "monitoring" | "none";
/** A value as the API carries it: decimal string, int, bool, enum/time string, symbol list. */
export type FieldValue = string | number | boolean | string[] | null;

export interface SettingsField {
  path: string;
  label: string;
  kind: FieldKind | string;
  unit: string | null;
  min: string | null;
  max: string | null;
  choices: string[] | null;
  description: string;
  direction: Direction | string;
  limit_kind: LimitKind | string;
  apply: "restart" | string;
  value: FieldValue;
  default: FieldValue;
  in_file: boolean;
}

export interface SettingsSection {
  key: string;
  title: string;
  fields: SettingsField[];
}

export interface StagedChange {
  id: string;
  path: string;
  op: "set" | "allowlist_add" | string;
  value: FieldValue;
  old: FieldValue;
  login: string | null;
  action_id: string | null;
  created_at: Iso;
  due_at: Iso;
  remaining_s: number;
}

export interface Recovery {
  at: Iso;
  reason: string;
  restored_backup: string;
  failed_hash: string;
}

export interface Settings {
  mode: string;
  file: {
    config_hash: string;
    file_hash: string;
    modified_at: Iso | null;
    valid: boolean;
    issues: { field: string; message: string }[];
    comments_preserved: boolean;
  };
  running: {
    daemon: "up" | "down" | "no_ui_socket" | string;
    config_hash: string | null;
    started_at: Iso | null;
    restart_required: boolean | null;
  };
  loosen_delay_s: number;
  delay_applies: boolean;
  sections: SettingsSection[];
  staged_available: boolean;
  staged: StagedChange[];
  recovery: Recovery | null;
  cli_only: string[];
}

export interface SecretItem {
  name: string;
  set: boolean | null;
  changed_at: Iso | null;
  required: boolean | null;
  features: string[];
  format: string;
}

export interface Secrets {
  daemon: "up" | "down" | "no_ui_socket" | string;
  restart_required: boolean | null;
  items: SecretItem[];
}

/** One row of `settings-apply` `result.changes`. */
export interface AppliedChange {
  path: string;
  label: string;
  old: FieldValue;
  new: FieldValue;
  direction: "tightens" | "loosens" | "neutral" | "unchanged" | string;
  applied: "now" | "staged" | "unchanged" | string;
  staged_id: string | null;
  due_at: Iso | null;
  added: string[] | null;
  removed: string[] | null;
}

export interface Change {
  path: string;
  value: FieldValue;
}

// ---------- U4b strategy editor ----------

export type EditMode = "file" | "staged" | "refused";

export interface StrategySource {
  name: string;
  status: string | null;
  created_by: string | null;
  version: string | null;
  sha256: string;
  bytes: number;
  content: string | null;
  too_large: boolean;
  redacted: boolean;
  parse_error: string | null;
  edit_mode: EditMode | string;
  edit_reason: string | null;
  review: { reviewed_at: Iso; sha256_prefix: string; matches_file: boolean } | null;
  review_required: boolean;
  staged: { version_id: number; sha256: string; created_at: Iso; login: string | null } | null;
}

export interface StrategyVersion {
  id: number;
  sha256: string;
  kind: "baseline" | "created" | "saved" | "staged" | "activated" | "archived" | "restored" | string;
  status: string | null;
  bytes: number;
  login: string | null;
  action_id: string | null;
  base_sha256: string | null;
  created_at: Iso;
  live: boolean;
  reviewed: boolean;
}

export interface StrategyVersionDetail extends StrategyVersion {
  content: string | null;
  redacted: boolean;
}

export interface StrategyDiff {
  from: { ref: string; sha256: string; bytes: number };
  to: { ref: string; sha256: string; bytes: number };
  identical: boolean;
  added: number;
  removed: number;
  diff: string;
  truncated: boolean;
}

export interface StrategyTemplate {
  name: string;
  description: string;
  sha256: string;
  bytes: number;
}

export interface ValidateError {
  code: string;
  message: string;
  line: number | null;
  path: string | null;
}

export interface Validation {
  valid: boolean;
  sha256: string;
  bytes: number;
  errors: ValidateError[];
  notes: string[];
  parsed: { name: string; status: string; created_by: string | null; version: string | null } | null;
  save: { mode: "file" | "staged" | "refused" | "new" | string; reason: string | null } | null;
}
