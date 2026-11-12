/** Envelope helpers shared by the mock routes (no state, no imports from the handler). */
export interface MockResponse {
  status: number;
  headers: Record<string, string>;
  body: unknown;
}

export const meta = (extra: Record<string, unknown> = {}) => ({ api_version: "1", server_time: new Date().toISOString().replace(/\.\d{3}Z$/, "Z"), ...extra });

export const ok = (data: unknown, extra: Record<string, unknown> = {}, headers: Record<string, string> = {}): MockResponse => ({
  status: 200,
  headers: { "Content-Type": "application/json; charset=utf-8", ...headers },
  body: { ok: true, data, meta: meta(extra) },
});

export const fail = (status: number, code: string, message: string, headers: Record<string, string> = {}): MockResponse => ({
  status,
  headers: { "Content-Type": "application/json; charset=utf-8", ...headers },
  body: { ok: false, error: { code, message } },
});

function decodeCursor(cursor: string | null): number {
  if (!cursor) return 0;
  try {
    return Number.parseInt(atob(cursor), 10);
  } catch {
    return Number.NaN;
  }
}

/** Keyset-like pagination over an in-memory list; the cursor is an opaque offset. */
export function page<T>(items: readonly T[], q: URLSearchParams, extra: Record<string, unknown> = {}): MockResponse {
  const limit = q.has("limit") ? Number(q.get("limit")) : 50;
  if (!Number.isInteger(limit) || limit < 1 || limit > 200) return fail(400, "bad_request", "limit must be an integer 1..200");
  const cursor = q.get("cursor");
  const offset = decodeCursor(cursor);
  if (cursor && (!Number.isFinite(offset) || offset > items.length)) return fail(400, "bad_cursor", "cursor does not match this list");
  const slice = items.slice(offset, offset + limit);
  const next = offset + limit < items.length ? btoa(String(offset + limit)) : null;
  return ok(slice, { limit, next_cursor: next, ...extra });
}

/** Deterministic 64-hex "sha256" for mock content (FNV-1a based, not cryptographic). */
export function mockSha(text: string): string {
  let out = "";
  let h = 0x811c9dc5;
  for (let round = 0; round < 8; round += 1) {
    for (let i = 0; i < text.length; i += 1) {
      h ^= text.charCodeAt(i) + round;
      h = Math.imul(h, 0x01000193) >>> 0;
    }
    out += h.toString(16).padStart(8, "0");
  }
  return out;
}
