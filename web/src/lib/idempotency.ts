/**
 * Idempotency keys for write actions (server: `[A-Za-z0-9_-]{16,64}`). One key belongs to one
 * operator intent (one opened confirmation): a double click, a resend after a dropped
 * connection, or a resend while the first is still running all reuse it, so the daemon acts at
 * most once and answers the stored outcome with `replayed: true`.
 */

function randomHex(bytes: number): string {
  const buf = new Uint8Array(bytes);
  crypto.getRandomValues(buf);
  return Array.from(buf, (b) => b.toString(16).padStart(2, "0")).join("");
}

export function newIdempotencyKey(): string {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  // Plain-http origins (no secure context) lack randomUUID but still have getRandomValues.
  const h = randomHex(16);
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-4${h.slice(13, 16)}-${((Number.parseInt(h.slice(16, 17), 16) & 0x3) | 0x8).toString(16)}${h.slice(17, 20)}-${h.slice(20, 32)}`;
}

/**
 * Whether the same key may be sent again after this failure: only when the outcome is unknown
 * or nothing ran yet for a reason that passes (no answer, 5xx, the first request still running,
 * another action in flight). A definitive answer (refused, bad input, not allowed) rotates the
 * key: a changed request with the old key would be `idempotency_conflict`.
 */
export function keepKeyAfter(status: number, code: string): boolean {
  if (status === 0) return true;
  if (status >= 500) return true;
  return code === "in_progress" || code === "busy";
}
