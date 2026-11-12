/** U5 promotion mock (stub: filled by the promotion work). */
import type { AuditEvent } from "../src/api/typesU2";
import type { MockResponse } from "./respond";
import type { ProfileDef } from "./profiles";
import type { ActionOut, ActionReq } from "./u3";

export function read(_def: ProfileDef, _rest: string, _q: URLSearchParams): MockResponse | null {
  return null;
}
export function run(_req: ActionReq, _def: ProfileDef, _id: string): ActionOut | null {
  return null;
}
export const audit = (_profile: string): AuditEvent[] => [];
export const modeOf = (_profile: string): string | null => null;
export function reset(): void {}
