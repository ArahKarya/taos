import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";
import { ApiError, get, onForbidden, onUnauthorized } from "../../src/api/client";
import { api } from "../../src/api/endpoints";
import { jar, server } from "./setup";

describe("api client", () => {
  it("returns 401 as ApiError and notifies the app (token mode)", async () => {
    jar.auth = "token";
    const listener = vi.fn();
    const off = onUnauthorized(listener);
    await expect(api.session()).rejects.toMatchObject({ status: 401, code: "unauthorized" });
    expect(listener).toHaveBeenCalledTimes(1);
    off();
  });

  it("unwraps the envelope after login (token mode)", async () => {
    jar.auth = "token";
    await api.login("demo-token-not-a-secret");
    const { data, meta } = await api.session();
    expect(data.auth).toBe("token");
    expect(data.profiles).toContain("demo");
    expect(meta.api_version).toBe("1");
  });

  it("tailnet mode needs no login and refuses one with 409", async () => {
    const { data } = await api.session();
    expect(data.auth).toBe("tailnet");
    expect(data.login_required).toBe(false);
    await expect(api.login("x")).rejects.toMatchObject({ status: 409, code: "login_not_used" });
  });

  it("a 403 on data requests notifies the forbidden listener, not the login", async () => {
    jar.scenario = "forbidden";
    const forbidden = vi.fn();
    const unauthorized = vi.fn();
    const offF = onForbidden(forbidden);
    const offU = onUnauthorized(unauthorized);
    await expect(api.session()).rejects.toMatchObject({ status: 403 });
    expect(forbidden).toHaveBeenCalledTimes(1);
    expect(unauthorized).not.toHaveBeenCalled();
    offF();
    offU();
  });

  it("maps 429 with Retry-After", async () => {
    server.use(
      http.post("*/api/v1/login", () =>
        HttpResponse.json({ ok: false, error: { code: "rate_limited", message: "x" } }, { status: 429, headers: { "Retry-After": "300" } }),
      ),
    );
    const err = await api.login("x").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).retryAfterS).toBe(300);
  });

  it("passes cursor and limit, and exposes next_cursor", async () => {
    const first = await api.decisions("demo", "all", { limit: 10 });
    expect(first.items).toHaveLength(10);
    expect(first.nextCursor).not.toBeNull();
    const second = await api.decisions("demo", "all", { limit: 10, cursor: first.nextCursor });
    expect(second.items[0]?.id).not.toBe(first.items[0]?.id);
  });

  it("sends server-side trade filters and reads kill switch history", async () => {
    const page = await api.trades("demo", "closed", { symbol: "ETH/USDT", limit: 50 });
    expect(page.items.length).toBeGreaterThan(0);
    expect(page.items.every((t) => t.symbol === "ETH/USDT")).toBe(true);
    const kills = await api.killSwitch("hl-micro");
    expect(kills.items[0]).toMatchObject({ action: "on", scope: "venue" });
  });

  it("logout sends JSON (415 otherwise) and candles refuse unknown symbols", async () => {
    await expect(api.logout()).resolves.toMatchObject({ data: { logged_out: true } });
    await expect(api.candles("demo", "DOGE/USDT", "1h")).rejects.toMatchObject({ status: 400 });
    await expect(api.decisions("demo", "all", { cursor: "not-a-cursor" })).rejects.toMatchObject({ code: "bad_cursor" });
  });

  it("treats 503 as unavailable with the server message", async () => {
    jar.scenario = "error";
    const err = (await get("/profiles/demo/jobs").catch((e: unknown) => e)) as ApiError;
    expect(err.isUnavailable).toBe(true);
    expect(err.message).toContain("journal");
  });

  it("reports network failures with code 'network'", async () => {
    server.use(http.get("*/api/v1/session", () => HttpResponse.error()));
    await expect(api.session()).rejects.toMatchObject({ code: "network", status: 0 });
  });
});
