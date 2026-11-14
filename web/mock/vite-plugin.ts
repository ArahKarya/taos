import type { IncomingMessage, ServerResponse } from "node:http";
import type { Connect, Plugin } from "vite";
import { activityStream, handleMock, logStreamTick, scenarioOf, sessionProfiles, streamOverviews, type MockRequest } from "./handler";

const CSP =
  "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'";

function readBody(req: IncomingMessage): Promise<string> {
  return new Promise((resolve) => {
    let body = "";
    req.on("data", (chunk: Buffer) => {
      body += chunk.toString("utf8");
    });
    req.on("end", () => resolve(body));
  });
}

function toMock(req: IncomingMessage, body: string | null): MockRequest {
  return {
    method: req.method ?? "GET",
    url: req.url ?? "/",
    cookie: req.headers.cookie ?? null,
    body,
    contentType: req.headers["content-type"] ?? null,
    headers: Object.fromEntries(Object.entries(req.headers).map(([k, v]) => [k.toLowerCase(), Array.isArray(v) ? v.join(", ") : (v ?? "")])),
  };
}

function stream(req: IncomingMessage, res: ServerResponse): void {
  const mreq = toMock(req, null);
  const visible = sessionProfiles(mreq);
  if (scenarioOf(mreq) === "forbidden") {
    res.writeHead(403, { "Content-Type": "application/json" }).end('{"ok":false,"error":{"code":"forbidden","message":"peer is not on the tailnet"}}');
    return;
  }
  if (!visible) {
    res.writeHead(401, { "Content-Type": "application/json" }).end('{"ok":false,"error":{"code":"unauthorized"}}');
    return;
  }
  if (scenarioOf(mreq) === "busy") {
    res.writeHead(503, { "Content-Type": "application/json", "Retry-After": "30" });
    res.end('{"ok":false,"error":{"code":"stream_busy","message":"stream cap reached"}}');
    return;
  }
  const params = new URL(req.url ?? "/", "http://mock.local").searchParams;
  const logs = params.get("logs");
  const activity = params.get("activity");
  if ((logs !== null && !visible.has(logs)) || (activity !== null && !visible.has(activity))) {
    res.writeHead(404, { "Content-Type": "application/json" }).end('{"ok":false,"error":{"code":"not_found","message":"not found"}}');
    return;
  }
  res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache", Connection: "keep-alive" });
  let id = 0;
  const send = (event: string, data: unknown) => {
    id += 1;
    res.write(`id: ${id}\nevent: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
  };
  res.write("retry: 5000\n\n");
  send("hello", { profiles: [...visible], interval_s: 3, heartbeat_s: 15, max_duration_s: 900, logs });
  const logTick = logs === null ? null : logStreamTick(logs, { level: params.get("level"), source: params.get("source"), q: params.get("q") });
  const activityTick = activity === null ? null : activityStream(activity);
  const tick = () => {
    for (const ev of streamOverviews(visible)) send("overview", ev);
    const ev = logTick?.();
    if (ev && ev.lines.length > 0) send("log", ev);
  };
  const liveTick = () => {
    const ev = activityTick?.();
    if (ev) send("activity", ev);
  };
  tick();
  liveTick();
  const overviewTimer = setInterval(tick, 3000);
  const activityTimer = activityTick ? setInterval(liveTick, 2000) : null;
  const heartbeat = setInterval(() => send("heartbeat", { server_time: new Date().toISOString() }), 15_000);
  req.on("close", () => {
    clearInterval(overviewTimer);
    if (activityTimer) clearInterval(activityTimer);
    clearInterval(heartbeat);
  });
}

function middleware(csp: boolean): Connect.NextHandleFunction {
  return (req, res, next) => {
    const url = req.url ?? "";
    if (!url.startsWith("/api/v1/")) {
      // Mirror the production headers on the SPA so CSP violations show up in tests.
      if (csp && url.startsWith("/app")) res.setHeader("Content-Security-Policy", CSP);
      next();
      return;
    }
    if (url.startsWith("/api/v1/stream")) {
      stream(req, res);
      return;
    }
    void readBody(req).then((body) => {
      const out = handleMock(toMock(req, body || null));
      res.writeHead(out.status, out.headers);
      res.end(JSON.stringify(out.body));
    });
  };
}

/** Serves the mock API from the Vite dev and preview servers (never part of the build output). */
export function mockApiPlugin(): Plugin {
  return {
    name: "taos-mock-api",
    configureServer(server) {
      server.middlewares.use(middleware(false));
    },
    configurePreviewServer(server) {
      server.middlewares.use(middleware(true));
    },
  };
}
