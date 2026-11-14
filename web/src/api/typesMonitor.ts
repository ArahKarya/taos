/**
 * Monitor Live contract (`GET /profiles/{p}/activity`, SSE `activity` on `/stream?activity=<p>`).
 * Shapes match tests/fixtures/ui_api/monitor/activity.json. The server sends only codes, names,
 * numbers and durations; never prompt/answer text, reasons or research text.
 */
import type { Iso } from "./types";

export type ActivityKind = "llm" | "data" | "strategy" | "risk" | "order" | "autopilot" | "backtest" | "scheduler" | "research";
export type ActivityPhase = "start" | "end" | "point";
export type AttrValue = string | number | boolean;

export interface ActivityEvent {
  seq: number;
  /** Shared by a start and its end (0 for a point). */
  span: number;
  phase: ActivityPhase;
  kind: ActivityKind;
  name: string;
  at: Iso;
  status: string | null;
  duration_ms: number | null;
  attrs: Record<string, AttrValue>;
}

export interface ScheduleRow {
  name: string;
  schedule: string;
  next_run_at: Iso | null;
  last_status: string | null;
}

export interface Activity {
  boot: string | null;
  /** Opaque; send it back as `?cursor=` for the events after the last one received. */
  cursor: string | null;
  /** The daemon restarted since the cursor: drop the old feed. */
  reset: boolean;
  /** Events between the cursor and the oldest kept one were dropped from the daemon's ring. */
  gap: boolean;
  more: boolean;
  capacity: number;
  daemon: { available: boolean; code: string | null };
  events: ActivityEvent[];
  running: ActivityEvent[];
  schedule: ScheduleRow[];
}

export type ActivityStreamData = ({ profile: string } & Activity) | { profile: string; error: { code: string; message: string } };
