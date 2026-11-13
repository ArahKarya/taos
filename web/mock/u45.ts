/**
 * U4/U5 mock dispatch: one place the handler and the U3 action runner call into. Each stage
 * lives in its own module (u4settings.ts, u4strategy.ts, u5.ts) with the same small interface:
 * a read router (null = not mine), an action runner (null = not mine), audit rows, a reset.
 */
import type { AuditEvent } from "../src/api/typesU2";
import type { Strategy } from "../src/api/types";
import type { MockResponse } from "./respond";
import type { ProfileDef } from "./profiles";
import type { ActionOut, ActionReq } from "./u3";
import * as autopilot from "./a1";
import * as settings from "./u4settings";
import * as strategy from "./u4strategy";
import * as promotion from "./u5";

/** Body keys, confirm and rate class of the U4/U5 actions (the server schema). */
export const SPECS_U45: Record<string, { keys: string[]; confirm?: boolean; confirmMode?: boolean; klass: string }> = {
  "settings-apply": { keys: ["base_hash", "changes"], confirm: true, klass: "settings" },
  "settings-cancel": { keys: ["staged_id"], klass: "settings" },
  "secret-set": { keys: ["name", "value"], confirm: true, klass: "secrets" },
  "secret-unset": { keys: ["name"], confirm: true, klass: "secrets" },
  "daemon-restart": { keys: [], confirm: true, klass: "restart" },
  "strategy-save": { keys: ["strategy", "content", "base_sha256"], klass: "control" },
  "strategy-create": { keys: ["strategy", "template"], klass: "control" },
  "strategy-activate": { keys: ["strategy", "sha256", "version_id"], confirm: true, klass: "control" },
  "strategy-archive": { keys: ["strategy"], confirm: true, klass: "control" },
  "strategy-restore": { keys: ["strategy", "to"], confirm: true, klass: "control" },
  promote: { keys: ["target", "paper_profile", "script_profile"], confirm: true, confirmMode: true, klass: "promotion" },
  "promote-commit": { keys: ["stage_id"], confirm: true, confirmMode: true, klass: "promotion" },
  "promote-cancel": { keys: ["stage_id"], klass: "control" },
  demote: { keys: ["target"], confirm: true, klass: "emergency" },
  // A1: switching the autopilot off is immediate and typed; rate class `control` (server schema).
  "autopilot-off": { keys: [], confirm: true, klass: "control" },
  // A1: a cycle now (only the scheduler's next run moves); typed, rate class `control`.
  "autopilot-run-now": { keys: [], confirm: true, klass: "control" },
};

export const LIMITS_U45: Record<string, [number, number]> = { settings: [10, 600], secrets: [5, 3600], restart: [3, 3600], promotion: [6, 3600] };

/** GET routes (`rest` = path after `/profiles/{p}/`). */
export function readU45(def: ProfileDef, rest: string, q: URLSearchParams): MockResponse | null {
  return settings.read(def, rest) ?? strategy.read(def, rest, q) ?? promotion.read(def, rest, q);
}

/** POST strategies/validate (not an action, but CSRF-protected like one). */
export const validateStrategy = strategy.validate;

/** The profile definition with web-created strategies added (detail route, backtests). */
export const defWithCreatedU4 = strategy.defWithCreated;

/** Runs a U4/U5 action after the U3 checks passed (identity, body keys, confirm, idempotency). */
export function runU45(req: ActionReq, def: ProfileDef, actionId: string): ActionOut | null {
  return settings.run(req, def, actionId) ?? strategy.run(req, def, actionId) ?? promotion.run(req, def, actionId) ?? autopilot.run(req, def, actionId);
}

export function auditU45(profile: string): AuditEvent[] {
  return [...settings.audit(profile), ...strategy.audit(profile), ...promotion.audit(profile)].sort((a, b) => b.at.localeCompare(a.at));
}

/** Strategy list as the U1 route answers it, with created/archived strategies laid over. */
export const strategiesOverlay = (profile: string, list: Strategy[]): Strategy[] => strategy.listOverlay(profile, list);
export const strategyStatusU45 = (profile: string, name: string): string | null => strategy.statusOf(profile, name);

/** Mode the profile's config.yaml holds now (promotion/demotion change it). */
export const modeOverlay = (profile: string): string | null => promotion.modeOf(profile);

export function resetU45(): void {
  settings.reset();
  strategy.reset();
  promotion.reset();
  autopilot.reset();
}

/** A1 `GET autopilot` (needs the cookies: `taos_mock_autopilot` forces a state). */
export const readA1 = autopilot.read;

export const U45_AUDIT_KINDS = ["promotion", "settings_change", "strategy_version"];
