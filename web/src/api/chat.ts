/**
 * Operator chat: POST the message (action header, JSON, idempotency key) and read the streamed
 * reply (SSE framing in the response body).
 */
import { parseSse } from "../lib/sse";
import { ApiError, apiUrl, emitUnauthorized } from "./client";
import { ACTION_HEADER, apiU3 } from "./endpointsU3";
import type { ChatEvent } from "./typesU3";

export const CHAT_MAX = 4000;

const KNOWN = new Set(["start", "delta", "done", "error"]);

function toEvent(name: string, raw: string): ChatEvent | null {
  if (!KNOWN.has(name)) return null;
  try {
    return { event: name, data: JSON.parse(raw) } as ChatEvent;
  } catch {
    return null;
  }
}

async function failure(res: Response): Promise<ApiError> {
  let code = "internal";
  try {
    const body = (await res.json()) as { error?: { code?: string } };
    code = body.error?.code ?? code;
  } catch {
    // Not JSON: keep the generic code.
  }
  if (res.status === 401) emitUnauthorized();
  return new ApiError(res.status, code, code);
}

/** Resolves when the stream ends; throws ApiError for a refused send or a broken connection. */
export async function sendChat(profile: string, message: string, idempotencyKey: string, onEvent: (ev: ChatEvent) => void, signal?: AbortSignal): Promise<void> {
  let res: Response;
  try {
    res = await fetch(apiUrl(apiU3.chatPath(profile)), {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "text/event-stream", [ACTION_HEADER]: "1", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify({ message, idempotency_key: idempotencyKey }),
      signal,
    });
  } catch {
    if (signal?.aborted) return;
    throw new ApiError(0, "network", "network");
  }
  if (!res.ok || !res.body) throw await failure(res);
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parsed = parseSse(buffer);
      buffer = parsed.rest;
      for (const e of parsed.events) {
        const ev = toEvent(e.event, e.data);
        if (ev) onEvent(ev);
      }
    }
  } catch {
    if (signal?.aborted) return;
    throw new ApiError(0, "network", "network");
  }
}
