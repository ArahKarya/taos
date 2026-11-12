import type { ChatTurn } from "../api/typesU3";

/**
 * Long-polls one chat turn until it is no longer `pending` (the server holds each request up to
 * `wait` seconds). Transient errors back off and keep polling; `signal` stops it (returns null).
 */
export async function pollTurn(fetchTurn: (id: string) => Promise<ChatTurn>, id: string, signal: AbortSignal, onWaiting?: () => void, backoffMs = 2000, minGapMs = 1000): Promise<ChatTurn | null> {
  let failures = 0;
  while (!signal.aborted) {
    const started = Date.now();
    try {
      const turn = await fetchTurn(id);
      failures = 0;
      if (turn.status !== "pending") return turn;
      onWaiting?.();
      // A server (or proxy) that answers "pending" at once must not turn this into a busy loop.
      const gap = minGapMs - (Date.now() - started);
      if (gap > 0) await new Promise((r) => setTimeout(r, gap));
    } catch (error) {
      failures += 1;
      if (failures >= 5) throw error;
      await new Promise((r) => setTimeout(r, backoffMs * failures));
    }
  }
  return null;
}
