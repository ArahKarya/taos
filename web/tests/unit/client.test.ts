import { http, HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";
import { ApiError, get, onUnauthorized } from "../../src/api/client";
import { api } from "../../src/api/endpoints";
import { jar, server } from "./setup";

describe("api client", () => {
  it("returns 401 as ApiError and notifies the app", async () => {
    const listener = vi.fn();
    const off = onUnauthorized(listener);
    await expect(api.session()).rejects.toMatchObject({ status: 401, code: "unauthorized" });
    expect(listener).toHaveBeenCalledTimes(1);
    off();
  });

  it("unwraps the envelope after login", async () => {
    await api.login("demo-token-not-a-secret");
    const { data, meta } = await api.session();
    expect(data.profiles).toContain("demo");
    expect(meta.api_version).toBe("1");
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
    await api.login("demo-token-not-a-secret");
    const first = await api.decisions("demo", "all", { limit: 10 });
    expect(first.items).toHaveLength(10);
    expect(first.nextCursor).not.toBeNull();
    const second = await api.decisions("demo", "all", { limit: 10, cursor: first.nextCursor });
    expect(second.items[0]?.id).not.toBe(first.items[0]?.id);
  });

  it("treats 503 as unavailable with the server message", async () => {
    await api.login("demo-token-not-a-secret");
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
