import { describe, expect, it } from "vitest";
import overviewFixture from "../../mock/fixtures/overview.json";
import type { Overview } from "../../src/api/types";
import { initialStreamState, isStale, streamReducer } from "../../src/live/streamState";

const ov = overviewFixture.data as unknown as Overview;

describe("stream reducer", () => {
  it("goes live on hello and takes the server's intervals", () => {
    const s = streamReducer(initialStreamState, { type: "hello", at: 1000, id: 1, data: { interval_s: 5, heartbeat_s: 20 } });
    expect(s.status).toBe("live");
    expect(s.heartbeatS).toBe(20);
    expect(s.lastId).toBe(1);
  });

  it("records per-profile errors and clears them on the next good overview", () => {
    let s = streamReducer(initialStreamState, { type: "overview", at: 1, id: 2, data: { profile: "demo", error: { code: "unavailable", message: "journal locked" } } });
    expect(s.errors.demo?.code).toBe("unavailable");
    s = streamReducer(s, { type: "overview", at: 2, id: 3, data: { profile: "demo", overview: ov } });
    expect(s.errors.demo).toBeUndefined();
  });

  it("reconnects after bye max_duration and ends on unauthorized", () => {
    const live = streamReducer(initialStreamState, { type: "heartbeat", at: 1, id: 1 });
    expect(streamReducer(live, { type: "bye", at: 2, reason: "max_duration" }).status).toBe("reconnecting");
    expect(streamReducer(live, { type: "bye", at: 2, reason: "unauthorized" }).status).toBe("ended");
  });

  it("falls back to polling when the stream is closed (503 stream_busy)", () => {
    expect(streamReducer(initialStreamState, { type: "error", at: 1, closed: true }).status).toBe("polling");
    expect(streamReducer(initialStreamState, { type: "error", at: 1, closed: false }).status).toBe("reconnecting");
  });

  it("flags stale data after two silent heartbeat periods", () => {
    const s = streamReducer(initialStreamState, { type: "hello", at: 0, id: 1, data: { interval_s: 5, heartbeat_s: 15 } });
    expect(isStale(s, 20_000)).toBe(false);
    expect(isStale(s, 36_000)).toBe(true);
    expect(isStale({ ...s, status: "polling" }, 999_999)).toBe(false);
  });
});
