import { fmtPct, usagePct, widthPct } from "../lib/decimal";

export type MeterLevel = "ok" | "warn" | "danger" | "none";

/** Below 60% calm, 60-80% warning, 80%+ danger: the same 80% line the API uses for `daily_loss_near_limit`. */
export function meterLevel(pct: number | null): MeterLevel {
  if (pct === null) return "none";
  if (pct >= 80) return "danger";
  if (pct >= 60) return "warn";
  return "ok";
}

const LEVEL_CLASS: Record<MeterLevel, string> = {
  ok: "text-profit",
  warn: "text-warn",
  danger: "text-loss",
  none: "text-muted",
};

/** Text bar of `cells` cells: `██████░░░░`. Rounds down so a bar is only full at 100%. */
export function blocks(pct: number, cells: number): { full: string; empty: string } {
  const filled = Math.min(cells, Math.max(0, Math.floor((pct / 100) * cells + 1e-9)));
  return { full: "█".repeat(filled), empty: "░".repeat(cells - filled) };
}

interface MeterProps {
  used: string | null | undefined;
  limit: string | null | undefined;
  label: string;
  cells?: number;
  /** Text after the bar; defaults to "used% / limit%" style supplied by the caller. */
  caption?: string;
  /** "usage" (default): calm → warning → danger as it fills. "neutral": one colour (e.g. confidence, where full is not bad). */
  tone?: "usage" | "neutral";
}

/** `[██████░░░░] 62%`, exposed to assistive tech as a meter. */
export function Meter({ used, limit, label, cells = 20, caption, tone = "usage" }: MeterProps) {
  const pct = usagePct(used, limit);
  const width = pct === null ? null : widthPct(pct);
  const level = tone === "neutral" ? "none" : meterLevel(pct === null ? null : Number(pct.toFixed(2)));
  const bar = blocks(width ?? 0, cells);
  const pctText = pct === null ? "-" : fmtPct(pct.toFixed(), 0);
  return (
    <span
      className="meter"
      role="meter"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={width ?? undefined}
      aria-valuetext={caption ?? pctText}
    >
      <span aria-hidden="true">
        <span className="text-muted">[</span>
        <span className={tone === "neutral" ? "text-pri" : LEVEL_CLASS[level]}>{bar.full}</span>
        <span className="text-line-strong meter-empty">{bar.empty}</span>
        <span className="text-muted">]</span>
      </span>
      <span className={level === "danger" ? "text-loss font-bold" : "text-bright"}>{pctText.padStart(4, " ")}</span>
      {caption ? <span className="text-muted">{caption}</span> : null}
    </span>
  );
}
