import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { unifiedDiff, validateText } from "../../mock/u4strategyText";
import type { StrategyDiff, ValidateError } from "../../src/api/typesU4";
import { errorText, outcomeText } from "../../src/i18n/u3";
import { modeNotice, u4s, validationCodeText } from "../../src/i18n/u4strategy";
import { activationBinding, errorsByLine, lineCount, parseUnifiedDiff, shortSha, sideBySide, utf8Bytes, validStrategyName } from "../../src/lib/editor";

const err = (line: number | null, code = "schema"): ValidateError => ({ code, message: `m${line}`, line, path: null });

describe("activation binds the shown text to the sha sent (review M1)", () => {
  const sha = "a".repeat(64);
  it("ok only when the displayed text's own sha and the dry-run sha equal the sha sent", () => {
    expect(activationBinding({ sendSha: sha, textSha: sha, validationSha: sha })).toBe("ok");
  });
  it("refuses an empty sha, a changed text, a dry-run of other text, or no dry-run", () => {
    expect(activationBinding({ sendSha: "", textSha: "", validationSha: "" })).toBe("empty");
    expect(activationBinding({ sendSha: sha, textSha: "b".repeat(64), validationSha: sha })).toBe("stale");
    expect(activationBinding({ sendSha: sha, textSha: sha, validationSha: "c".repeat(64) })).toBe("stale");
    expect(activationBinding({ sendSha: sha, textSha: sha, validationSha: null })).toBe("no_dry_run");
  });
});

describe("editor helpers", () => {
  it("counts lines like the gutter (a trailing newline adds none)", () => {
    expect(lineCount("")).toBe(1);
    expect(lineCount("a")).toBe(1);
    expect(lineCount("a\nb")).toBe(2);
    expect(lineCount("a\nb\n")).toBe(2);
  });

  it("maps validation errors to gutter lines; no line or out of range goes to the general list", () => {
    const { byLine, general } = errorsByLine([err(3), err(3, "risk_overrides"), err(null), err(99), err(0)], 10);
    expect(byLine.get(3)?.map((e) => e.code)).toEqual(["schema", "risk_overrides"]);
    expect(general).toHaveLength(3);
  });

  it("validates strategy names like the server", () => {
    expect(validStrategyName("ema-trend")).toBe(true);
    expect(validStrategyName("0x")).toBe(true);
    expect(validStrategyName("-x")).toBe(false);
    expect(validStrategyName("Ema")).toBe(false);
    expect(validStrategyName("_baru")).toBe(false);
    expect(validStrategyName("a".repeat(65))).toBe(false);
  });

  it("counts UTF-8 bytes and shortens hashes", () => {
    expect(utf8Bytes("é")).toBe(2);
    expect(shortSha("4b1ebbbbbbbbbbbbbb")).toBe("4b1ebbbbbbbb");
    expect(shortSha(null)).toBe("-");
  });

  it("parses the fixture diff with line numbers", () => {
    const d = (JSON.parse(readFileSync(join(__dirname, "../../mock/fixtures/u4/strategy/diff.json"), "utf8")) as { data: StrategyDiff }).data;
    const rows = parseUnifiedDiff(d.diff);
    expect(rows.map((r) => r.kind)).toEqual(["meta", "meta", "hunk", "del", "add"]);
    expect(rows[3]).toMatchObject({ oldNo: 8, newNo: null });
    expect(rows[4]).toMatchObject({ oldNo: null, newNo: 8 });
    const pairs = sideBySide(rows);
    expect(pairs).toHaveLength(2);
    expect(pairs[1]?.left?.text).toContain("fast: 20");
    expect(pairs[1]?.right?.text).toContain("fast: 10");
  });

  it("pairs uneven change blocks with empty cells and keeps context on both sides", () => {
    const { diff } = unifiedDiff("a\nb\nc\nd", "a\nx\ny\nc\nd", "live", "7");
    const pairs = sideBySide(parseUnifiedDiff(diff));
    const rows = pairs.filter((p) => p.kind === "row");
    expect(rows[0]).toMatchObject({ left: { text: "a" }, right: { text: "a" } });
    expect(rows.some((p) => p.left === null && p.right?.text === "y")).toBe(true);
  });
});

describe("mock validator (line numbers the UI maps)", () => {
  it("reports fast >= slow on the signal line and loosening overrides on their line", () => {
    const text = "---\nname: x\nstatus: draft\nsignals:\n  - { type: ema_cross, fast: 60, slow: 50 }\nrisk_overrides:\n  max_order_pct: 5\n---\n";
    const r = validateText(text, "x");
    expect(r.errors.map((e) => [e.code, e.line])).toEqual([
      ["schema", 5],
      ["risk_overrides", 7],
    ]);
  });
});

describe("U4b text", () => {
  it("every validation error code of the contract has a word", () => {
    for (const c of ["too_large", "encoding", "frontmatter", "yaml", "schema", "name", "schedule", "risk_overrides", "symbols", "venues", "event_source"]) {
      expect(u4s.errorCode).toHaveProperty(c);
      expect(validationCodeText(c)).toBe(u4s.errorCode[c]);
    }
    expect(validationCodeText("brand_new")).toBe("brand_new");
  });

  it("every refusal of §3 and every result_code is translated; unknown codes fall back with the code", () => {
    const refusals = ["unknown_strategy", "unknown_version", "invalid_strategy", "status_changed", "created_by_changed", "archived", "base_changed", "too_large", "contains_secret", "symlink_refused", "not_regular_file", "already_archived", "exists", "unknown_template", "sha_mismatch", "already_active", "validation_failed", "overrides_loosen", "not_archived", "file_changed"];
    for (const rc of refusals) expect(errorText("refused", rc)).not.toMatch(/Ditolak server \(/);
    expect(errorText("refused", "brand_new")).toContain("brand_new");
    const outcomes: [string, string][] = [
      ["strategy-save", "saved"],
      ["strategy-save", "staged"],
      ["strategy-create", "created"],
      ["strategy-activate", "activated"],
      ["strategy-archive", "archived"],
      ["strategy-restore", "restored"],
    ];
    for (const [a, c] of outcomes) expect(outcomeText(a, c)).not.toMatch(/Server menjawab/);
    expect(outcomeText("strategy-save", "nope")).toContain("nope");
  });

  it("edit-mode notices name the reason, also for an unknown one", () => {
    expect(modeNotice("staged", "active", null)).toContain("active");
    expect(modeNotice("refused", "archived", "archived")).toContain(u4s.editReason.archived ?? "?");
    expect(modeNotice("refused", null, "weird")).toContain("weird");
  });
});
