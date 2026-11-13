/** A1 autopilot: the status read and the web actions (`autopilot-off`, `autopilot-run-now`, U3). */
import { get, type Result } from "./client";
import { postAction, type ActionArgs } from "./endpointsU3";
import type { Autopilot } from "./typesA1";
import type { ActionResult } from "./typesU3";

const p = (profile: string) => `/profiles/${encodeURIComponent(profile)}`;

export const apiA1 = {
  autopilot: (profile: string) => get<Autopilot>(`${p(profile)}/autopilot`),
  /** Immediate and risk-reducing; the body carries only the typed profile name and the key. */
  off: (profile: string, x: ActionArgs): Promise<Result<ActionResult>> => postAction(profile, "autopilot-off", x),
  /** Moves only the scheduler's next cycle to now; the body again carries only name and key. */
  runNow: (profile: string, x: ActionArgs): Promise<Result<ActionResult>> => postAction(profile, "autopilot-run-now", x),
};
