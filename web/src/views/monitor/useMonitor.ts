import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { API_BASE, ApiError, emitUnauthorized } from "../../api/client";
import { apiMonitor } from "../../api/endpointsMonitor";
import type { Activity, ActivityStreamData } from "../../api/typesMonitor";
import { feedReducer, initialFeed, type FeedState } from "../../lib/monitor";

/** Fallback when the stream is refused (503 stream_busy, cap 4 per address): poll this often. */
export const POLL_MS = 3000;
const STREAM_RETRY_MS = 30_000;

export type Transport = "connecting" | "stream" | "polling";

export interface MonitorFeed {
  state: FeedState;
  transport: Transport;
  error: unknown;
  pause: () => void;
  resume: () => void;
}

function parse(raw: string): ActivityStreamData | null {
  try {
    return JSON.parse(raw) as ActivityStreamData;
  } catch {
    return null;
  }
}

/**
 * Live activity of one profile: the newest events from GET /activity, then `activity` events of
 * `/stream?activity=<p>` (its own stream, like the log tail). Refused or closed stream = polling
 * with the cursor until the stream opens again. Paused = new events are held, not lost.
 */
export function useMonitor(profile: string): MonitorFeed {
  const [state, dispatch] = useReducer(feedReducer, initialFeed);
  const [transport, setTransport] = useState<Transport>("connecting");
  const [error, setError] = useState<unknown>(null);
  const cursor = useRef<string | null>(null);

  useEffect(() => {
    let stopped = false;
    let source: EventSource | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;

    const apply = (data: Activity) => {
      if (data.cursor) cursor.current = data.cursor;
      dispatch({ type: "data", data });
      setError(null);
    };

    const poll = async () => {
      if (stopped || source) return;
      if (typeof document === "undefined" || !document.hidden) {
        try {
          apply((await apiMonitor.activity(profile, cursor.current)).data);
        } catch (e) {
          if (stopped) return;
          // A cursor from a restarted dashboard/daemon: start over from the newest events.
          if (e instanceof ApiError && e.code === "bad_cursor") cursor.current = null;
          setError(e);
        }
      }
      if (!stopped && !source) timer = setTimeout(() => void poll(), POLL_MS);
    };

    const openStream = () => {
      if (stopped) return;
      if (typeof EventSource === "undefined") {
        setTransport("polling");
        void poll();
        return;
      }
      source = new EventSource(`${API_BASE}/stream?activity=${encodeURIComponent(profile)}`, { withCredentials: true });
      source.addEventListener("hello", () => setTransport("stream"));
      source.addEventListener("activity", (e) => {
        const data = parse((e as MessageEvent<string>).data);
        if (!data || data.profile !== profile) return;
        if ("error" in data) setError(new ApiError(503, data.error.code, data.error.message));
        else apply(data);
      });
      source.addEventListener("bye", (e) => {
        const reason = parse((e as MessageEvent<string>).data) as { reason?: string } | null;
        if (reason?.reason === "unauthorized") {
          source?.close();
          emitUnauthorized();
        }
      });
      source.onerror = () => {
        if (source?.readyState !== EventSource.CLOSED) return;
        source.close();
        source = null;
        setTransport("polling");
        void poll();
        retry = setTimeout(() => {
          if (timer) clearTimeout(timer);
          openStream();
        }, STREAM_RETRY_MS);
      };
    };

    const start = async () => {
      try {
        apply((await apiMonitor.activity(profile)).data);
      } catch (e) {
        if (stopped) return;
        setError(e);
        if (e instanceof ApiError && e.status === 404) return;
      }
      openStream();
    };
    void start();
    return () => {
      stopped = true;
      source?.close();
      if (timer) clearTimeout(timer);
      if (retry) clearTimeout(retry);
    };
  }, [profile]);

  return {
    state,
    transport,
    error,
    pause: useCallback(() => dispatch({ type: "pause" }), []),
    resume: useCallback(() => dispatch({ type: "resume" }), []),
  };
}
