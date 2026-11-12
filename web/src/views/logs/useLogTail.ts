import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { API_BASE, ApiError, emitUnauthorized } from "../../api/client";
import { apiU2 } from "../../api/endpointsU2";
import type { LogEvent, LogLine } from "../../api/typesU2";
import { initialTail, tailReducer, type TailLine, type TailState } from "../../lib/logTail";

/** First history page (GET /logs is newest first, at most 200). */
export const HISTORY_LIMIT = 200;
/** Fallback when the stream is refused (503 stream_busy, cap 4 per address): poll this often. */
export const POLL_MS = 5000;
const STREAM_RETRY_MS = 30_000;

export interface Line extends TailLine {
  ts: string | null;
  session: string | null;
  detail: string | null;
  truncated: boolean;
}

export function toLine(l: LogLine): Line {
  return { id: l.id, ts: l.ts, level: l.level, source: l.logger ?? "", message: l.message, session: l.session, detail: l.detail, truncated: l.truncated };
}

export type TailTransport = "connecting" | "stream" | "polling";

export interface TailNotices {
  available: boolean;
  /** The stream skipped records (more than 200 / 256 KiB in one tick). */
  dropped: boolean;
  rotatedAt: number | null;
  olderCursor: string | null;
  olderExpired: boolean;
  loadingOlder: boolean;
}

export interface LogTail {
  state: TailState<Line>;
  error: unknown;
  loaded: boolean;
  transport: TailTransport;
  notices: TailNotices;
  pause: () => void;
  resume: () => void;
  scrolled: (atBottom: boolean) => void;
  loadOlder: () => void;
  reload: () => void;
}

const NOTICES: TailNotices = { available: true, dropped: false, rotatedAt: null, olderCursor: null, olderExpired: false, loadingOlder: false };

function parse(raw: string): LogEvent | null {
  try {
    return JSON.parse(raw) as LogEvent;
  } catch {
    return null;
  }
}

/**
 * Live tail of one profile's `taos.log`: history from GET /logs, then `log` events of
 * `/stream?logs=<p>` (a second stream next to the overview stream). If the stream is refused it
 * falls back to polling the newest page. Lines keep arriving while paused (held, not lost).
 */
/** The tail starts fresh on mount; `onReload` remounts it (the parent bumps its key). */
export function useLogTail(profile: string, onReload: () => void): LogTail {
  const [state, dispatch] = useReducer(tailReducer<Line>, undefined, () => initialTail<Line>());
  const [error, setError] = useState<unknown>(null);
  const [loaded, setLoaded] = useState(false);
  const [transport, setTransport] = useState<TailTransport>("connecting");
  const [notices, setNotices] = useState<TailNotices>(NOTICES);
  const olderRef = useRef<string | null>(null);

  useEffect(() => {
    let stopped = false;
    let source: EventSource | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;

    const poll = async () => {
      // A reopened stream takes over; polling stops.
      if (stopped || source) return;
      if (typeof document === "undefined" || !document.hidden) {
        try {
          const page = await apiU2.logs(profile, { limit: HISTORY_LIMIT });
          if (stopped) return;
          dispatch({ type: "append", lines: page.items.map(toLine).reverse() });
          setError(null);
        } catch (e) {
          if (!stopped) setError(e);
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
      source = new EventSource(`${API_BASE}/stream?logs=${encodeURIComponent(profile)}`, { withCredentials: true });
      source.addEventListener("hello", () => setTransport("stream"));
      source.addEventListener("log", (e) => {
        const data = parse((e as MessageEvent<string>).data);
        if (!data || data.profile !== profile) return;
        dispatch({ type: "append", lines: data.lines.map(toLine) });
        if (data.dropped || data.rotated) {
          setNotices((n) => ({ ...n, dropped: n.dropped || data.dropped, rotatedAt: data.rotated ? Date.now() : n.rotatedAt }));
        }
      });
      source.addEventListener("bye", (e) => {
        let reason: string | undefined;
        try {
          reason = (JSON.parse((e as MessageEvent<string>).data) as { reason?: string }).reason;
        } catch {
          reason = undefined;
        }
        if (reason === "unauthorized") {
          source?.close();
          emitUnauthorized();
        }
      });
      source.onerror = () => {
        if (source?.readyState !== EventSource.CLOSED) return;
        // Refused (stream_busy) or gone: poll now, try the stream again later.
        source.close();
        source = null;
        setTransport("polling");
        void poll();
        retryTimer = setTimeout(() => {
          if (timer) clearTimeout(timer);
          openStream();
        }, STREAM_RETRY_MS);
      };
    };

    const start = async () => {
      try {
        const page = await apiU2.logs(profile, { limit: HISTORY_LIMIT });
        if (stopped) return;
        olderRef.current = page.nextCursor;
        setNotices((n) => ({ ...n, available: page.meta.available !== false, olderCursor: page.nextCursor }));
        dispatch({ type: "append", lines: page.items.map(toLine).reverse() });
        setLoaded(true);
        if (page.meta.available !== false) openStream();
      } catch (e) {
        if (stopped) return;
        setError(e);
        setLoaded(true);
        if (!(e instanceof ApiError && e.status === 404)) timer = setTimeout(() => void start(), POLL_MS);
      }
    };
    void start();
    return () => {
      stopped = true;
      source?.close();
      if (timer) clearTimeout(timer);
      if (retryTimer) clearTimeout(retryTimer);
    };
  }, [profile]);

  const loadOlder = useCallback(() => {
    const cursor = olderRef.current;
    if (!cursor) return;
    setNotices((n) => ({ ...n, loadingOlder: true }));
    apiU2
      .logs(profile, { limit: HISTORY_LIMIT, cursor })
      .then((page) => {
        olderRef.current = page.nextCursor;
        dispatch({ type: "prepend", lines: page.items.map(toLine).reverse() });
        setNotices((n) => ({ ...n, loadingOlder: false, olderCursor: page.nextCursor, olderExpired: page.meta.cursor_expired === true }));
      })
      .catch((e: unknown) => {
        setNotices((n) => ({ ...n, loadingOlder: false }));
        setError(e);
      });
  }, [profile]);

  return {
    state,
    error,
    loaded,
    transport,
    notices,
    pause: useCallback(() => dispatch({ type: "pause" }), []),
    resume: useCallback(() => dispatch({ type: "resume" }), []),
    scrolled: useCallback((atBottom: boolean) => dispatch({ type: "scrolled", atBottom }), []),
    loadOlder,
    reload: onReload,
  };
}
