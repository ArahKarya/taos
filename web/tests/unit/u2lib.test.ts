import { describe, expect, it } from "vitest";
import { dagRows } from "../../src/lib/dag";
import { appendCapped, initialTail, isAtBottom, lineMatches, tailReducer, toggleOf, visibleLines, type LevelToggle, type TailLine } from "../../src/lib/logTail";
import { inlineText, MAX_SOURCE_CHARS, parseInline, parseMarkdown } from "../../src/lib/markdown";

const line = (id: number, level = "INFO", source = "taos.run", message = `m${id}`): TailLine => ({ id: String(id), level, source, message });
const ALL = new Set<LevelToggle>(["DEBUG", "INFO", "WARN", "ERROR"]);

describe("markdown subset", () => {
  it("parses headings, lists, code, quotes, rules and tables", () => {
    const md = "# Judul\n\nTeks **tebal** dan *miring* dan `kode`.\n\n- satu\n- dua\n  - anak\n\n1. a\n2. b\n\n```yaml\nk: v\n```\n\n> kutip\n\n---\n\n| a | b |\n|---|---|\n| 1 | 2 |";
    const b = parseMarkdown(md);
    expect(b.map((x) => x.t)).toEqual(["h", "p", "ul", "ol", "code", "quote", "hr", "table"]);
    const ul = b[2];
    expect(ul?.t === "ul" && ul.items[1]?.sub[0]?.t).toBe("ul");
    const code = b[4];
    expect(code?.t === "code" && code.lang).toBe("yaml");
    expect(code?.t === "code" && code.v).toBe("k: v");
  });

  it("keeps raw HTML as text and never produces an element type for it", () => {
    const b = parseMarkdown('<script>alert(1)</script>\n\n<img src=x onerror="y">');
    expect(b.every((x) => x.t === "p")).toBe(true);
    expect(b[0]?.t === "p" && inlineText(b[0].c)).toBe("<script>alert(1)</script>");
  });

  it("turns links into link nodes with the target as data (rendered as text)", () => {
    const n = parseInline("lihat [docs](https://example.com/x) atau <https://a.b/c>");
    expect(n.filter((x) => x.t === "link").map((x) => (x.t === "link" ? x.href : ""))).toEqual(["https://example.com/x", "https://a.b/c"]);
  });

  it("leaves snake_case names alone and handles escapes", () => {
    expect(inlineText(parseInline("max_order_pct dan risk_per_trade"))).toBe("max_order_pct dan risk_per_trade");
    expect(parseInline("max_order_pct").every((x) => x.t === "text")).toBe(true);
    expect(inlineText(parseInline("\\*bukan miring\\*"))).toBe("*bukan miring*");
  });

  it("caps the source and deep nesting", () => {
    const huge = "a".repeat(MAX_SOURCE_CHARS + 10);
    const b = parseMarkdown(huge);
    expect(b[0]?.t === "p" && inlineText(b[0].c).length).toBe(MAX_SOURCE_CHARS);
    expect(() => parseMarkdown(">".repeat(500) + " x")).not.toThrow();
    expect(() => parseInline("*".repeat(400) + "x" + "*".repeat(400))).not.toThrow();
  });
});

describe("log tail", () => {
  it("maps levels to the four toggles", () => {
    expect(["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"].map(toggleOf)).toEqual(["DEBUG", "INFO", "WARN", "ERROR", "ERROR"]);
  });

  it("deduplicates overlapping polls and caps the buffer", () => {
    const a = appendCapped([line(1), line(2)], [line(2), line(3)], 10);
    expect(a.lines.map((l) => l.id)).toEqual(["1", "2", "3"]);
    expect(a.added).toBe(1);
    const b = appendCapped(a.lines, [line(4), line(5)], 3);
    expect(b.lines.map((l) => l.id)).toEqual(["3", "4", "5"]);
    expect(b.dropped).toBe(2);
  });

  it("counts unseen lines only while scrolled up, and clears at the bottom", () => {
    let s = tailReducer(initialTail<TailLine>(), { type: "append", lines: [line(1)] });
    expect(s.unseen).toBe(0);
    s = tailReducer(s, { type: "scrolled", atBottom: false });
    s = tailReducer(s, { type: "append", lines: [line(2), line(3)] });
    expect(s.unseen).toBe(2);
    s = tailReducer(s, { type: "scrolled", atBottom: true });
    expect(s.unseen).toBe(0);
  });

  it("holds lines while paused and releases them on resume", () => {
    let s = tailReducer(initialTail<TailLine>(), { type: "append", lines: [line(1)] });
    s = tailReducer(s, { type: "pause" });
    s = tailReducer(s, { type: "append", lines: [line(2)] });
    expect(s.lines).toHaveLength(1);
    expect(s.held).toHaveLength(1);
    s = tailReducer(s, { type: "resume" });
    expect(s.lines.map((l) => l.id)).toEqual(["1", "2"]);
    expect(s.held).toHaveLength(0);
  });

  it("filters by level, source prefix and text; caps the DOM to the newest lines", () => {
    const lines = [line(1, "DEBUG"), line(2, "ERROR", "taos.risk.engine", "R9 ditolak"), line(3, "INFO", "taos.oms")];
    expect(lineMatches(lines[1] as TailLine, { levels: new Set(["ERROR"]), source: "taos.risk", text: "r9" })).toBe(true);
    expect(lineMatches(lines[0] as TailLine, { levels: new Set(["INFO"]), source: "", text: "" })).toBe(false);
    const many = Array.from({ length: 50 }, (_, i) => line(i));
    const v = visibleLines(many, { levels: ALL, source: "", text: "" }, 10);
    expect(v.rows.map((l) => l.id)).toEqual(Array.from({ length: 10 }, (_, i) => String(40 + i)));
    expect(v.hidden).toBe(40);
  });

  it("treats a few pixels from the end as the bottom", () => {
    expect(isAtBottom({ scrollTop: 980, scrollHeight: 1500, clientHeight: 500 })).toBe(true);
    expect(isAtBottom({ scrollTop: 800, scrollHeight: 1500, clientHeight: 500 })).toBe(false);
  });
});

describe("dag rows", () => {
  it("orders by depth, indents, and names join inputs", () => {
    const rows = dagRows([
      { key: "synth", deps: ["a", "b"] },
      { key: "a", deps: ["scan"] },
      { key: "b", deps: ["scan"] },
      { key: "scan", deps: [] },
    ]);
    expect(rows.map((r) => [r.node.key, r.depth])).toEqual([["scan", 0], ["a", 1], ["b", 1], ["synth", 2]]);
    expect(rows[1]?.prefix).toBe("├─ ");
    expect(rows[2]?.prefix).toBe("└─ ");
    expect(rows[3]?.joins).toEqual(["a", "b"]);
  });

  it("survives cycles and unknown dependencies", () => {
    const rows = dagRows([{ key: "x", deps: ["y", "ghost"] }, { key: "y", deps: ["x"] }]);
    expect(rows).toHaveLength(2);
  });
});
