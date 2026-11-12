/**
 * Countdowns from the server's `remaining_s` (U4 staged changes, U5 stage). The server's own
 * clock decides when something is due, so the UI never compares the client clock with an ISO
 * time: it anchors `remaining_s` to the moment the answer arrived and counts down from there.
 */
import { useEffect, useState } from "react";

/** Absolute client time (ms) at which `remainingS` reaches zero, given when the data arrived. */
export function deadlineOf(remainingS: number, receivedAt: number): number {
  return receivedAt + Math.max(0, remainingS) * 1000;
}

/** Whole seconds left until `deadline` (never negative). */
export function secondsLeft(deadline: number, now: number): number {
  return Math.max(0, Math.ceil((deadline - now) / 1000));
}

/** `mm:ss`, or `h:mm:ss` from one hour. */
export function clockText(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  const mm = String(m).padStart(2, "0");
  const ss = String(sec).padStart(2, "0");
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

/** Re-renders every second while mounted; returns the current client time. */
export function useNow(intervalMs = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(id);
  }, [intervalMs]);
  return now;
}

/** Seconds left of a `remaining_s` received at `receivedAt` (TanStack `dataUpdatedAt`). */
export function useRemaining(remainingS: number | null | undefined, receivedAt: number): number | null {
  const now = useNow();
  if (remainingS === null || remainingS === undefined) return null;
  return secondsLeft(deadlineOf(remainingS, receivedAt), now);
}
