/** U4b strategy editor mock (stub: filled by the strategy-editor work). */
import type { AuditEvent } from "../src/api/typesU2";
import type { Strategy } from "../src/api/types";
import type { MockResponse } from "./respond";
import type { ProfileDef } from "./profiles";
import type { ActionOut, ActionReq } from "./u3";

export function read(_def: ProfileDef, _rest: string, _q: URLSearchParams): MockResponse | null {
  return null;
}
export function validate(_def: ProfileDef, _body: Record<string, unknown>): MockResponse | null {
  return null;
}
export function run(_req: ActionReq, _def: ProfileDef, _id: string): ActionOut | null {
  return null;
}
export const audit = (_profile: string): AuditEvent[] => [];
export const listOverlay = (_profile: string, list: Strategy[]): Strategy[] => list;
export const statusOf = (_profile: string, _name: string): string | null => null;
export function reset(): void {}
