/** Monitor Live: the activity read (cursor-based); the live path is the SSE `activity` event. */
import { get, type Result } from "./client";
import type { Activity } from "./typesMonitor";

export const ACTIVITY_LIMIT = 200;

export const apiMonitor = {
  activity: (profile: string, cursor: string | null = null): Promise<Result<Activity>> =>
    get<Activity>(`/profiles/${encodeURIComponent(profile)}/activity`, { cursor, limit: ACTIVITY_LIMIT }),
};
