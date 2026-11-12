import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import type { AgentSession, AuditEvent } from "../../src/api/typesU2";
import { u2 } from "../../src/i18n/u2";
import { auditText, auditTone, fieldLabel, fieldText, isKnownAuditCode, kindLabel, refTarget, wibDay } from "../../src/lib/audit";
import { countdown, spanSeconds } from "../../src/lib/countdown";
import { compareOverride, eventSources, hostOf, overrideRows, scalarParams } from "../../src/lib/strategy";
import { sessionTree } from "../../src/views/agents/AgentView";
import { levelLabel, sourceOptions } from "../../src/views/logs/LogView";
import { toLine } from "../../src/views/logs/useLogTail";

const fixture = <T,>(name: string): T => (JSON.parse(readFileSync(join(__dirname, "../../mock/fixtures/u2", `${name}.json`), "utf8")) as { data: T }).data;
const AUDIT = fixture<AuditEvent[]>("audit");

describe("audit translations (by summary_code)", () => {
  it("every fixture row has an Indonesian sentence without leftover placeholders", () => {
    for (const e of AUDIT) {
      expect(isKnownAuditCode(e.summary_code), e.summary_code).toBe(true);
      const text = auditText(e);
      expect(text, e.id).not.toMatch(/\{|\?\)|undefined/);
      expect(text.length).toBeGreaterThan(10);
    }
  });

  it("every code in the contract table has a translation", () => {
    const codes = ["loss_limit_trip", "kill_on", "kill_off", "panic_on", "panic_off", "tx_fee_waived", "reconciliation_mismatch", "reconciliation_error", "risk_config_first_seen", "operator_order", "guardian_triggered", "guardian_executed", "guardian_failed", "strategy_status_changed", "strategy_activated", "memory_proposal_accepted", "memory_proposal_rejected", "pipeline_run_started", "webhook_wake"];
    for (const c of codes) expect(u2.audit.summary[c], c).toBeTruthy();
  });

  it("reads the fields into the sentence", () => {
    const kill = AUDIT.find((e) => e.summary_code === "loss_limit_trip") as AuditEvent;
    expect(auditText(kill)).toBe("Kill switch kill menyala otomatis oleh R15 (venue hl).");
    const order = AUDIT.find((e) => e.kind === "operator_order") as AuditEvent;
    expect(auditText(order)).toContain("lolos Risk Engine");
    expect(auditText({ ...order, fields: { ...order.fields, outcome: "rejected", failed_check: "R9" } })).toContain("ditolak R9");
  });

  it("falls back for unknown codes and kinds", () => {
    const e: AuditEvent = { ...(AUDIT[0] as AuditEvent), kind: "brand_new", summary_code: "brand_new_code" };
    expect(auditText(e)).toBe("Catatan brand new (brand_new_code).");
    expect(auditTone(e)).toBe("skip");
    expect(kindLabel("kill_switch")).toBe("kill switch");
    expect(fieldLabel("mystery_field")).toBe("mystery field");
  });

  it("formats field values without touching ids or hashes", () => {
    expect(fieldText("1234.5", "qty")).toBe("1,234.5");
    expect(fieldText("1234", "config_hash")).toBe("1234");
    expect(fieldText(true)).toBe("ya");
    expect(fieldText(null)).toBe("-");
  });

  it("links refs to the screen that shows them, or to nothing", () => {
    expect(refTarget({ type: "kill_switch_event", id: "k2" }, "demo")?.href).toBe("/risiko/demo#kill-history");
    expect(refTarget({ type: "order_intent", id: "i7" }, "demo")?.href).toBe("/trading/demo#decisions");
    expect(refTarget({ type: "strategy", id: "momentum" }, "demo")?.href).toBe("/strategi/demo/momentum");
    expect(refTarget({ type: "strategy_curation", id: "4" }, "demo", { strategy: "momentum" })?.href).toBe("/strategi/demo/momentum");
    expect(refTarget({ type: "pipeline_run", id: "r1" }, "demo")?.href).toBe("/riset/demo?run=r1");
    expect(refTarget({ type: "agent_session", id: "s1" }, "demo")?.href).toBe("/agent/demo?sesi=s1");
    expect(refTarget({ type: "tx_fee", id: "x" }, "demo")).toBeNull();
    expect(refTarget(null, "demo")).toBeNull();
  });

  it("groups by the WIB day", () => {
    expect(wibDay("2026-11-11T17:30:00Z")).toBe("2026-11-12");
    expect(wibDay("2026-11-11T16:59:00Z")).toBe("2026-11-11");
  });
});

describe("strategy helpers", () => {
  it("compares overrides in the stricter direction of each limit", () => {
    expect(compareOverride("max_order_pct", "2", "5")).toBe("tighter");
    expect(compareOverride("max_order_pct", "5", "5")).toBe("equal");
    expect(compareOverride("max_order_pct", "6", "5")).toBe("looser");
    expect(compareOverride("min_stop_atr_mult", "3", "2")).toBe("tighter");
    expect(compareOverride("max_order_pct", "2", null)).toBe("unknown");
    const rows = overrideRows({ max_gross_exposure_pct: "50" }, [{ key: "max_gross_exposure_pct", check: "R10", value: "100", unit: "pct", used: null, note: null, note_code: null }]);
    expect(rows[0]).toMatchObject({ verdict: "tighter", profileValue: "100", check: "R10" });
  });

  it("reads params and event sources from the fixture", () => {
    const d = fixture<{ signals: { type: string; params: Record<string, never> }[] }>("strategy_detail");
    const event = d.signals.find((x) => x.type === "event");
    expect(eventSources(event?.params ?? {})).toEqual([{ channel: "rss", url: "https://example.com/feed.xml" }]);
    expect(scalarParams({ fast: 12, slow: null, sources: [] } as never)).toEqual([{ key: "fast", text: "12" }, { key: "slow", text: "-" }]);
    expect(hostOf("https://example.com/a")).toBe("example.com");
    expect(hostOf("not a url")).toBe("not a url");
  });
});

describe("countdown", () => {
  it("counts down and up", () => {
    const now = Date.parse("2026-11-11T05:00:00Z");
    expect(countdown("2026-11-11T08:30:00Z", now)).toMatchObject({ ahead: true, text: "3j 30m" });
    expect(countdown("2026-11-11T04:59:00Z", now)).toMatchObject({ ahead: false, text: "1m" });
    expect(countdown("garbage", now)).toBeNull();
    expect(spanSeconds("2026-11-11T04:00:00Z", "2026-11-11T04:01:10Z")).toBe(70);
    expect(spanSeconds("2026-11-11T04:00:00Z", null)).toBeNull();
  });
});

describe("log lines", () => {
  it("maps API records and labels levels in words", () => {
    const items = fixture<Parameters<typeof toLine>[0][]>("logs");
    const lines = items.map(toLine);
    expect(lines[0]).toMatchObject({ level: "ERROR", source: "taos.marketdata.ws" });
    expect(lines[0]?.detail).toContain("Traceback");
    expect(levelLabel("WARNING")).toBe("WARN ");
    expect(levelLabel("CRITICAL")).toBe("CRIT ");
    expect(levelLabel(null)).toBe("?    ");
    expect(sourceOptions(lines)).toEqual(["taos.marketdata", "taos.oms"]);
  });
});

describe("agent session tree", () => {
  const base: AgentSession = fixture<AgentSession[]>("agent_sessions")[0] as AgentSession;
  it("nests loaded sub-agents under their parent and keeps orphans on top", () => {
    const parent = { ...base, id: "s1", parent_id: null, origin: "scheduler" };
    const child = { ...base, id: "s2", parent_id: "s1" };
    const orphan = { ...base, id: "s3", parent_id: "gone" };
    const rows = sessionTree([parent, orphan, child]);
    expect(rows.map((r) => [r.s.id, r.depth])).toEqual([["s1", 0], ["s2", 1], ["s3", 0]]);
    expect(rows[0]?.children).toBe(1);
  });
  it("survives a self-parent", () => {
    expect(sessionTree([{ ...base, id: "x", parent_id: "x" }])).toHaveLength(1);
  });
});
