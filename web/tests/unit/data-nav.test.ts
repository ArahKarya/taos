import { describe, expect, it } from "vitest";
import { COMMAND_WORDS, resolveCommand } from "../../src/app/terminal";
import { VIEWS, viewForPath, viewHref } from "../../src/app/views";

describe("DATA command", () => {
  it("opens the data screen (any case, optional GO)", () => {
    for (const raw of ["DATA", "data", " Data GO "]) {
      const t = resolveCommand(raw);
      expect(t?.kind, raw).toBe("view");
      if (t?.kind === "view") expect(t.view.id).toBe("data");
    }
    expect(COMMAND_WORDS).toContain("DATA");
  });

  it("has a per-profile path and unique hotkey, and is not a phone tab", () => {
    const data = VIEWS.find((v) => v.id === "data");
    expect(data?.perProfile).toBe(true);
    expect(viewHref(data as NonNullable<typeof data>, "demo")).toBe("/data/demo");
    expect(viewForPath("/data/demo").id).toBe("data");
    expect(new Set(VIEWS.map((v) => v.key)).size).toBe(VIEWS.length);
    expect(new Set(VIEWS.map((v) => v.letter)).size).toBe(VIEWS.length);
    expect(data?.tab).toBeUndefined();
  });
});
