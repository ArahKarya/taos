/**
 * Idempotency keys for write actions. One key belongs to one operator intent (one opened
 * confirmation): a double click, a retry after a dropped connection, or a resubmit while the
 * first answer is still unknown all reuse it, so the server acts at most once.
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
 * Whether the same key may be sent again after this failure. Only when the outcome is unknown
 * (no answer, a gateway error, or the server saying the first request is still running): then
 * the server must see the same key so it can return the first result instead of acting twice.
 * A definitive refusal (4xx) means nothing happened; a changed request needs a fresh key, or
 * the server would rightly answer "same key, different body".
 */
export function keepKeyAfter(status: number, code: string): boolean {
  if (status === 0) return true;
  if (status >= 500) return true;
  return code === "action_in_progress" || code === "idempotency_in_progress";
}
