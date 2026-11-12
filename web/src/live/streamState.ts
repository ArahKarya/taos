/**
 * Pure state machine for the SSE connection, kept free of EventSource so it is unit-testable.
 *   connecting -> live            first event received
 *   live       -> reconnecting    EventSource error while it retries by itself
 *   *          -> polling         the stream is closed (503 stream_busy, cap reached, network)
 *   *          -> ended           server said bye/unauthorized
 */
import type { Overview } from "../api/types";

export type StreamStatus = "connecting" | "live" | "reconnecting" | "polling" | "ended";

export interface StreamState {
  status: StreamStatus;
  lastEventAt: number | null;
  lastId: number | null;
  heartbeatS: number;
  intervalS: number;
  errors: Record<string, { code: string; message: string }>;
}

export const initialStreamState: StreamState = {
  status: "connecting",
  lastEventAt: null,
  lastId: null,
  heartbeatS: 15,
  intervalS: 5,
  errors: {},
};

export type StreamEvent =
  | { type: "hello"; at: number; id: number | null; data: { interval_s?: number; heartbeat_s?: number } }
  | { type: "overview"; at: number; id: number | null; data: OverviewEventData }
  | { type: "heartbeat"; at: number; id: number | null }
  | { type: "bye"; at: number; reason: string }
  | { type: "error"; at: number; closed: boolean }
  | { type: "reopen"; at: number };

export type OverviewEventData =
  | { profile: string; overview: Overview }
  | { profile: string; error: { code: string; message: string } };

function received(state: StreamState, at: number, id: number | null): StreamState {
  return { ...state, status: "live", lastEventAt: at, lastId: id ?? state.lastId };
}

export function streamReducer(state: StreamState, event: StreamEvent): StreamState {
  switch (event.type) {
    case "hello":
      return {
        ...received(state, event.at, event.id),
        heartbeatS: event.data.heartbeat_s ?? state.heartbeatS,
        intervalS: event.data.interval_s ?? state.intervalS,
      };
    case "overview": {
      const next = received(state, event.at, event.id);
      const { [event.data.profile]: _dropped, ...rest } = state.errors;
      void _dropped;
      const errors = "error" in event.data ? { ...rest, [event.data.profile]: event.data.error } : rest;
      return { ...next, errors };
    }
    case "heartbeat":
      return received(state, event.at, event.id);
    case "bye":
      // max_duration/shutdown: EventSource reconnects on its own; unauthorized ends the session.
      return { ...state, status: event.reason === "unauthorized" ? "ended" : "reconnecting" };
    case "error":
      return { ...state, status: event.closed ? "polling" : "reconnecting" };
    case "reopen":
      return { ...state, status: "connecting" };
  }
}

/** No event (not even a heartbeat) for two heartbeat periods: the numbers on screen may be old. */
export function isStale(state: StreamState, now: number): boolean {
  if (state.status === "polling" || state.status === "ended") return false;
  if (state.lastEventAt === null) return state.status === "reconnecting";
  return now - state.lastEventAt > state.heartbeatS * 2 * 1000 + state.intervalS * 1000;
}
