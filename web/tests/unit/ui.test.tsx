import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { filterCommands, matchScore } from "../../src/app/commands";
import { decisionMatches, decisiveCheck, summarize } from "../../src/lib/checks";
import { feedHealth, pnlTodayPct, reconHealth, serverAlerts } from "../../src/lib/health";
import { fmtAgeSeconds, fmtClock } from "../../src/lib/time";
import { blocks, Meter, meterLevel } from "../../src/ui/Meter";
import { direction, Signed } from "../../src/ui/Signed";
import { sparkline } from "../../src/ui/Spark";
import { stepCursor } from "../../src/ui/useListCursor";
import decisionsFixture from "../../mock/fixtures/decisions.json";
import type { Decision } from "../../src/api/types";

const decision = decisionsFixture.data[0] as unknown as Decision;

describe("Signed (PnL) never relies on colour alone", () => {
  it("shows ▲ and + for profit", () => {
    const { container } = render(<Signed value="45.5" currency="USDT" />);
    expect(container.textContent).toContain("▲");
    expect(container.textContent).toContain("+45.50");
    expect(container.querySelector(".up")).not.toBeNull();
    expect(screen.getByText(/naik/)).toBeInTheDocument();
  });
  it("shows ▼ and - for loss", () => {
    const { container } = render(<Signed value="-3.1" />);
    expect(container.textContent).toContain("▼");
    expect(container.textContent).toContain("-3.10");
    expect(container.querySelector(".down")).not.toBeNull();
  });
  it("renders a dash for unknown (null is not zero)", () => {
    const { container } = render(<Signed value={null} />);
    expect(container.textContent).toBe("-");
    expect(direction("0")).toBe("flat");
  });
});

describe("Meter", () => {
  it("builds block bars that are only full at 100%", () => {
    expect(blocks(62, 10)).toEqual({ full: "██████", empty: "░░░░" });
    expect(blocks(99.9, 10).full).toHaveLength(9);
    expect(blocks(100, 10).full).toHaveLength(10);
  });
  it("levels: calm, warn at 60, danger at 80", () => {
    expect(meterLevel(10)).toBe("ok");
    expect(meterLevel(60)).toBe("warn");
    expect(meterLevel(86)).toBe("danger");
    expect(meterLevel(null)).toBe("none");
  });
  it("is exposed as role=meter with a value", () => {
    render(<Meter used="1.71" limit="2" label="Rugi harian" />);
    const m = screen.getByRole("meter", { name: "Rugi harian" });
    expect(m).toHaveAttribute("aria-valuenow", "85.5");
  });
});

describe("helpers", () => {
  it("sparkline scales decimals into 8 block levels", () => {
    expect(sparkline(["1", "2", "3"], 10)).toBe("▁▅█");
    expect(sparkline(["5", "5"], 10)).toBe("▄▄");
    expect(sparkline([], 10)).toBe("");
    expect(sparkline(Array.from({ length: 100 }, (_, i) => String(i)), 10)).toHaveLength(10);
  });
  it("list cursor steps with j/k/arrows and clamps", () => {
    expect(stepCursor("j", 0, 3)).toBe(1);
    expect(stepCursor("ArrowDown", 2, 3)).toBe(2);
    expect(stepCursor("k", 0, 3)).toBe(0);
    expect(stepCursor("End", 0, 3)).toBe(2);
    expect(stepCursor("x", 0, 3)).toBeNull();
    expect(stepCursor("j", 0, 0)).toBeNull();
  });
  it("command palette matches subsequences", () => {
    expect(matchScore("trd", "Trading")).not.toBeNull();
    expect(matchScore("zzz", "Trading")).toBeNull();
    const cmds = [
      { id: "a", group: "Buka", label: "Trading", run: () => undefined },
      { id: "b", group: "Skema", label: "kertas", run: () => undefined },
    ];
    expect(filterCommands(cmds, "kert").map((c) => c.id)).toEqual(["b"]);
  });
  it("time is shown in WIB", () => {
    expect(fmtClock("2026-11-11T04:55:00Z")).toBe("11:55:00");
    expect(fmtAgeSeconds(5400)).toBe("1j 30m");
    expect(fmtAgeSeconds(84509)).toBe("23j 28m");
    expect(fmtAgeSeconds(2 * 86400 + 3 * 3600)).toBe("2h 3j");
    expect(fmtAgeSeconds(-5)).toBe("0s");
  });
  it("derives PnL % and health from the fixture shapes", () => {
    expect(pnlTodayPct({ value: "1045.5", at: null, age_s: null, realized: null, unrealized: null, day_start: "1000", peak: null, pnl_today: "45.5", drawdown_pct: null })?.startsWith("4.55")).toBe(true);
    expect(reconHealth([{ venue: "paper", status: "mismatch", at: null, age_s: 120, diffs: 1 }]).tag).toBe("fail");
    expect(feedHealth({ available: false, reason: "daemon is not running", venue: null, transport: null, quotes: [] }).tag).toBe("off");
  });
  it("warns about TLS expiry and reload errors", () => {
    const base = { tls: true, tls_status: { not_after: "2026-11-20T00:00:00Z", days_left: 8, last_reload_error: null, last_reload_at: null } };
    expect(serverAlerts(base as never).map((a) => a.code)).toEqual(["tls_expiring"]);
    expect(serverAlerts({ tls: true, tls_status: { not_after: null, days_left: 60, last_reload_error: "bad key", last_reload_at: null } } as never)[0]?.severity).toBe("critical");
    expect(serverAlerts({ tls: false, tls_status: null } as never)).toEqual([]);
  });
  it("finds why a decision was rejected", () => {
    expect(decisiveCheck(decision)?.check).toBe("R9");
    expect(summarize(decision.checks)).toEqual({ passed: 2, failed: 1, skipped: 1, unknown: 0 });
    expect(decisionMatches(decision, "r9 btc")).toBe(true);
    expect(decisionMatches(decision, "eth")).toBe(false);
  });
});
