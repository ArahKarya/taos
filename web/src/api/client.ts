import type { ApiErrorBody, ApiOk, Meta, Page } from "./types";

export const API_BASE = "/api/v1";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly retryAfterS: number | null;
  /** Structured extras some errors carry (U3: e.g. `until` of a resume rule). */
  readonly details: Record<string, unknown> | null;

  constructor(status: number, code: string, message: string, retryAfterS: number | null = null, details: Record<string, unknown> | null = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.retryAfterS = retryAfterS;
    this.details = details;
  }

  get isUnauthorized(): boolean {
    return this.status === 401;
  }
  get isUnavailable(): boolean {
    return this.status === 503;
  }
}

type Listener = () => void;
const unauthorizedListeners = new Set<Listener>();

/** Any 401 from any request sends the app back to the login screen. */
export function onUnauthorized(listener: Listener): () => void {
  unauthorizedListeners.add(listener);
  return () => unauthorizedListeners.delete(listener);
}

export function emitUnauthorized(): void {
  for (const listener of unauthorizedListeners) listener();
}

const forbiddenListeners = new Set<(error: ApiError) => void>();

/** 403 on a data request: this device is not allowed (tailnet mode), not a login problem. */
export function onForbidden(listener: (error: ApiError) => void): () => void {
  forbiddenListeners.add(listener);
  return () => forbiddenListeners.delete(listener);
}

const AUTH_ROUTES = ["/login", "/logout"];

/** U3 §2.1 `act_reason` codes: refusals of acting, never "this device is not allowed". */
const ACT_REASONS = new Set(["token_mode", "local_peer", "not_privilege_separated", "identity_unavailable", "tagged_node", "no_operators_configured", "not_operator", "node_not_allowed"]);

function retryAfter(res: Response): number | null {
  const raw = res.headers.get("Retry-After");
  if (!raw) return null;
  const n = Number.parseInt(raw, 10);
  return Number.isFinite(n) ? n : null;
}

/** Extra keys of an error body (U3: `action_id`, `result_code`), or null when there are none. */
function errorExtras(error: Record<string, unknown>): Record<string, unknown> | null {
  const extras = Object.fromEntries(Object.entries(error).filter(([k]) => k !== "code" && k !== "message"));
  return Object.keys(extras).length > 0 ? extras : null;
}

function isEnvelope(body: unknown): body is ApiOk<unknown> | ApiErrorBody {
  return typeof body === "object" && body !== null && "ok" in body;
}

async function readJson(res: Response): Promise<unknown> {
  try {
    return await res.json();
  } catch {
    return null;
  }
}

/** Absolute same-origin URL (also lets Node's fetch work under the unit-test DOM). */
export function apiUrl(path: string): string {
  const origin = typeof window !== "undefined" ? window.location.origin : "http://localhost";
  return new URL(`${API_BASE}${path}`, origin).toString();
}

export interface Result<T> {
  data: T;
  meta: Meta;
}

/** 503 `busy` (connection cap): retry quietly, honouring Retry-After, at most this often. */
export const BUSY_RETRIES = 4;
const BUSY_MAX_WAIT_S = 5;

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

export interface RequestOptions {
  /** Quietly retry 503 `busy`. Off for write actions: a retry there is the operator's call. */
  retryBusy?: boolean;
}

export async function request<T>(path: string, init: RequestInit = {}, opts: RequestOptions = {}): Promise<Result<T>> {
  const retryBusy = opts.retryBusy ?? true;
  for (let attempt = 0; ; attempt += 1) {
    try {
      return await requestOnce<T>(path, init);
    } catch (error) {
      const busy = error instanceof ApiError && error.status === 503 && error.code === "busy";
      if (!busy || !retryBusy || attempt >= BUSY_RETRIES) throw error;
      // Retry-After (1 s from the server) doubled per attempt, capped: no error flashes meanwhile.
      const waitS = Math.min((error.retryAfterS ?? 1) * 2 ** attempt, BUSY_MAX_WAIT_S);
      await sleep(waitS * 1000);
    }
  }
}

async function requestOnce<T>(path: string, init: RequestInit): Promise<Result<T>> {
  let res: Response;
  try {
    res = await fetch(apiUrl(path), {
      credentials: "same-origin",
      ...init,
      headers: { Accept: "application/json", ...(init.headers ?? {}) },
    });
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") throw new ApiError(0, "aborted", "aborted");
    throw new ApiError(0, "network", "network");
  }
  const body = await readJson(res);
  if (res.ok && isEnvelope(body) && body.ok) {
    return { data: body.data as T, meta: body.meta };
  }
  const code = isEnvelope(body) && !body.ok ? body.error.code : res.status === 421 ? "host" : "internal";
  const message = isEnvelope(body) && !body.ok ? (body.error.message ?? code) : res.statusText;
  const details = isEnvelope(body) && !body.ok ? errorExtras(body.error) : null;
  const error = new ApiError(res.status, code, message, retryAfter(res), details);
  if (error.isUnauthorized) emitUnauthorized();
  // A refused action (403 from the action rules) is an outcome to show, not "device not allowed".
  // `strategies/validate` follows the action rules too (token mode answers 403 token_mode).
  const isAction = path.includes("/actions/") || path.endsWith("/strategies/validate");
  // A 403 carrying an act reason (e.g. chat history without identity) is "cannot act", not a
  // device that is off the tailnet.
  if (error.status === 403 && !AUTH_ROUTES.includes(path) && !isAction && !ACT_REASONS.has(error.code)) for (const l of forbiddenListeners) l(error);
  throw error;
}

export type Query = Record<string, string | number | undefined | null>;

export function qs(query: Query = {}): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value !== undefined && value !== null && value !== "") params.set(key, String(value));
  }
  const s = params.toString();
  return s ? `?${s}` : "";
}

export async function get<T>(path: string, query?: Query): Promise<Result<T>> {
  return request<T>(`${path}${qs(query)}`);
}

export async function getPage<T>(path: string, query?: Query): Promise<Page<T>> {
  const { data, meta } = await get<T[]>(path, query);
  return { items: data, nextCursor: meta.next_cursor ?? null, meta };
}

export async function post<T>(path: string, body?: unknown): Promise<Result<T>> {
  return request<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}
