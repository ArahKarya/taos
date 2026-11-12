import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll } from "vitest";
import { CHAT_PATH, chatRoute, handleMock, resetMock } from "../../mock/handler";

/** A one-cookie jar so the mock session behaves like the browser's HttpOnly cookie. */
export const jar = { cookie: "" as string, scenario: "normal", auth: "tailnet" as "tailnet" | "token", extra: "" as string };

export const server = setupServer(
  http.all("*/api/v1/*", async ({ request }) => {
    const body = request.method === "GET" || request.method === "HEAD" ? null : await request.text();
    const mreq = {
      method: request.method,
      url: request.url,
      cookie: [jar.cookie, `taos_mock=${jar.scenario}`, `taos_auth=${jar.auth}`, jar.extra].filter(Boolean).join("; "),
      body,
      contentType: request.headers.get("content-type"),
      headers: Object.fromEntries([...request.headers.entries()].map(([k, v]) => [k.toLowerCase(), v])),
    };
    if (request.method === "POST" && CHAT_PATH.test(new URL(request.url).pathname)) {
      const r = chatRoute(mreq);
      if ("error" in r) return HttpResponse.json(r.error.body as Record<string, unknown>, { status: r.error.status });
      const enc = new TextEncoder();
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          for (const f of r.frames) controller.enqueue(enc.encode(f));
          controller.close();
        },
      });
      return new HttpResponse(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    }
    const out = handleMock(mreq);
    const setCookie = out.headers["Set-Cookie"];
    if (setCookie) {
      const pair = setCookie.split(";")[0] ?? "";
      jar.cookie = pair.endsWith("=") ? "" : pair;
    }
    const headers = { ...out.headers };
    delete headers["Set-Cookie"];
    return HttpResponse.json(out.body as Record<string, unknown>, { status: out.status, headers });
  }),
);

beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  cleanup();
  server.resetHandlers();
  resetMock();
  jar.cookie = "";
  jar.scenario = "normal";
  jar.auth = "tailnet";
  jar.extra = "";
  try {
    window.localStorage.clear();
  } catch {
    // ignore
  }
});
afterAll(() => server.close());

// jsdom lacks these; the app guards for them but components call them.
if (!window.matchMedia) {
  window.matchMedia = (query: string) =>
    ({ matches: false, media: query, onchange: null, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {}, dispatchEvent: () => false }) as unknown as MediaQueryList;
}
if (!HTMLElement.prototype.scrollIntoView) HTMLElement.prototype.scrollIntoView = () => undefined;
if (!HTMLDialogElement.prototype.showModal) {
  HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
    this.removeAttribute("open");
  };
}
