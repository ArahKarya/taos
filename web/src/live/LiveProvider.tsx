import { useQueryClient } from "@tanstack/react-query";
import { createContext, useContext, useEffect, useReducer, type ReactNode } from "react";
import { API_BASE, emitUnauthorized, type Result } from "../api/client";
import type { Overview } from "../api/types";
import { qk } from "../api/keys";
import { initialStreamState, streamReducer, type OverviewEventData, type StreamState } from "./streamState";

const LiveContext = createContext<StreamState>(initialStreamState);

const STREAM_RETRY_MS = 30_000;

function parse<T>(raw: string): T | null {
  try {
    return JSON.parse(raw) as T;
  } catch {
    return null;
  }
}

function eventId(e: MessageEvent): number | null {
  const n = Number.parseInt(e.lastEventId, 10);
  return Number.isFinite(n) ? n : null;
}

export function LiveProvider({ children }: { children: ReactNode }) {
  const [state, dispatch] = useReducer(streamReducer, initialStreamState);
  const queryClient = useQueryClient();

  useEffect(() => {
    if (typeof EventSource === "undefined") {
      dispatch({ type: "error", at: Date.now(), closed: true });
      return;
    }
    let source: EventSource | null = null;
    let retry: ReturnType<typeof setTimeout> | null = null;

    const open = () => {
      dispatch({ type: "reopen", at: Date.now() });
      source = new EventSource(`${API_BASE}/stream`, { withCredentials: true });
      source.addEventListener("hello", (e) => {
        const data = parse<{ interval_s?: number; heartbeat_s?: number }>(e.data) ?? {};
        dispatch({ type: "hello", at: Date.now(), id: eventId(e), data });
      });
      source.addEventListener("overview", (e) => {
        const data = parse<OverviewEventData>(e.data);
        if (!data) return;
        if ("overview" in data) {
          const result: Result<Overview> = {
            data: data.overview,
            meta: { api_version: "1", server_time: new Date().toISOString() },
          };
          queryClient.setQueryData(qk.overview(data.profile), result);
        }
        dispatch({ type: "overview", at: Date.now(), id: eventId(e), data });
      });
      source.addEventListener("heartbeat", (e) => dispatch({ type: "heartbeat", at: Date.now(), id: eventId(e) }));
      source.addEventListener("bye", (e) => {
        const reason = parse<{ reason?: string }>(e.data)?.reason ?? "unknown";
        dispatch({ type: "bye", at: Date.now(), reason });
        if (reason === "unauthorized") {
          source?.close();
          emitUnauthorized();
        }
      });
      source.onerror = () => {
        const closed = source?.readyState === EventSource.CLOSED;
        dispatch({ type: "error", at: Date.now(), closed });
        if (closed) {
          // Non-200 (e.g. 503 stream_busy): EventSource gives up; poll and try again later.
          source?.close();
          retry = setTimeout(open, STREAM_RETRY_MS);
        }
      };
    };

    open();
    return () => {
      source?.close();
      if (retry) clearTimeout(retry);
    };
  }, [queryClient]);

  return <LiveContext.Provider value={state}>{children}</LiveContext.Provider>;
}

export function useLive(): StreamState {
  return useContext(LiveContext);
}

/** Overview queries poll only when the stream is not delivering. */
export function usePollInterval(pollS: number): number | false {
  const { status } = useLive();
  return status === "live" ? false : pollS * 1000;
}
