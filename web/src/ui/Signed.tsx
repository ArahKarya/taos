import { fmtPct, fmtSigned, signOf } from "../lib/decimal";
import { useFlash } from "./useFlash";

export type Direction = "up" | "down" | "flat";

export function direction(value: string | null | undefined): Direction {
  const s = signOf(value);
  return s > 0 ? "up" : s < 0 ? "down" : "flat";
}

export const GLYPH: Record<Direction, string> = { up: "▲", down: "▼", flat: "·" };
const SPOKEN: Record<Direction, string> = { up: "naik", down: "turun", flat: "datar" };

interface SignedProps {
  value: string | null | undefined;
  currency?: string;
  /** Render as a percentage instead of an amount. */
  pct?: boolean;
  dp?: number;
  glyph?: boolean;
  className?: string;
}

/**
 * PnL-style number: explicit sign, ▲/▼ glyph and colour, so profit/loss never relies on colour.
 * Flashes once when a live update changes it.
 */
export function Signed({ value, currency = "", pct = false, dp = 2, glyph = true, className = "" }: SignedProps) {
  const flash = useFlash(value);
  if (value == null) return <span className={`text-muted ${className}`}>-</span>;
  const dir = direction(value);
  const text = pct ? fmtPct(value, dp, true) : fmtSigned(value, currency);
  return (
    <span className={`${dir} ${flash} whitespace-nowrap ${className}`}>
      {glyph ? (
        <span aria-hidden="true">{GLYPH[dir]} </span>
      ) : null}
      <span className="sr-only">{SPOKEN[dir]} </span>
      {text}
    </span>
  );
}
