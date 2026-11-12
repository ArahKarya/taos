import Big from "big.js";
import { toBig } from "../lib/decimal";

const LEVELS = "▁▂▃▄▅▆▇█";

/**
 * Scales a decimal series into block characters. Uses big.js for min/max/ratio; the only number
 * produced is a level index 0..7 for display.
 */
export function sparkline(values: readonly string[], cells: number): string {
  const nums = values.map((v) => toBig(v)).filter((v): v is Big => v !== null);
  if (nums.length === 0) return "";
  const sampled = resample(nums, cells);
  let min = sampled[0] as Big;
  let max = sampled[0] as Big;
  for (const n of sampled) {
    if (n.lt(min)) min = n;
    if (n.gt(max)) max = n;
  }
  const span = max.minus(min);
  return sampled
    .map((n) => {
      if (span.eq(0)) return LEVELS[3];
      const idx = Math.round(Number(n.minus(min).div(span).times(LEVELS.length - 1).toFixed(3)));
      return LEVELS[idx];
    })
    .join("");
}

/** Keeps the last value of each bucket (never averages), like the API's downsampling. */
function resample(nums: Big[], cells: number): Big[] {
  if (nums.length <= cells) return nums;
  const out: Big[] = [];
  for (let i = 0; i < cells; i += 1) {
    const end = Math.floor(((i + 1) * nums.length) / cells) - 1;
    out.push(nums[Math.max(end, 0)] as Big);
  }
  return out;
}

interface SparkProps {
  values: readonly string[];
  cells?: number;
  label: string;
  tone?: "up" | "down" | "flat";
}

export function Spark({ values, cells = 24, label, tone = "flat" }: SparkProps) {
  const line = sparkline(values, cells);
  if (!line) return <span className="text-muted">-</span>;
  return (
    <span role="img" aria-label={label} className={tone === "flat" ? "text-pri" : tone}>
      {line}
    </span>
  );
}
