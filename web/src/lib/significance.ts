/**
 * Edge vs random entries (Q1, pure). Backtest results arrive as untyped JSON, so the block is
 * checked here before any component reads it; a missing or malformed block is "no test".
 */
import type { BacktestTrial, Significance } from "../api/typesQ1";
import type { TagKind } from "../ui/Tag";
import { normalize, toBig, type Sign } from "./decimal";

/** Spec §1.4: below this many independent episodes the result is not evidence either way. */
export const MIN_EPISODES = 20;

const KIND: Record<string, TagKind> = { strong: "ok", suggestive: "warn", random_like: "fail", insufficient: "skip" };

export function sigKind(status: string): TagKind {
  return KIND[status] ?? "info";
}

type Obj = Record<string, unknown>;
const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);
const isInt = (v: unknown): v is number => typeof v === "number" && Number.isInteger(v);
/** Review M6: the 64-bit seed exceeds 2^53, so the API sends it as decimal digits (display only). */
const SEED = /^\d{1,20}$/;
function seedText(v: unknown): string | null {
  if (typeof v === "string") return SEED.test(v) ? v : null;
  // Older stored jobs carry a JSON number: already rounded by JSON.parse, still shown as digits.
  return isInt(v) && v >= 0 ? String(v) : null;
}
const optStr = (v: unknown): string | null | false => (v === null || v === undefined ? null : typeof v === "string" ? v : false);

/** The §1.4 object (strings for decimals) or null. */
export function parseSignificance(v: unknown): Significance | null {
  if (!isObj(v) || typeof v.status !== "string") return null;
  const ints = ["trades", "episodes", "runs", "trials"] as const;
  const strs = ["observed_pct", "random_median_pct", "random_p95_pct"] as const;
  if (!ints.every((k) => isInt(v[k])) || !strs.every((k) => typeof v[k] === "string")) return null;
  const pValue = optStr(v.p_value);
  const pAdj = optStr(v.p_adjusted);
  const seed = seedText(v.seed);
  if (pValue === false || pAdj === false || seed === null) return null;
  return {
    status: v.status,
    trades: v.trades as number,
    excluded: isInt(v.excluded) ? v.excluded : 0,
    episodes: v.episodes as number,
    runs: v.runs as number,
    observed_pct: v.observed_pct as string,
    random_median_pct: v.random_median_pct as string,
    random_p95_pct: v.random_p95_pct as string,
    p_value: pValue,
    trials: v.trials as number,
    p_adjusted: pAdj,
    seed,
    notes: Array.isArray(v.notes) ? v.notes.filter((n): n is string => typeof n === "string") : [],
  };
}

export function parseTrial(v: unknown): BacktestTrial | null {
  if (!isObj(v) || !isInt(v.configs) || typeof v.kind !== "string") return null;
  return { spec_sha: typeof v.spec_sha === "string" ? v.spec_sha : "", grid_key: typeof v.grid_key === "string" ? v.grid_key : "", configs: v.configs, kind: v.kind };
}

/** With too few episodes p is still computed but must read as "not enough data" (§1.4). */
export function showsP(s: Significance): boolean {
  return s.status !== "insufficient";
}

/** §3.4: advisory only, never an automatic pause. */
export function pauseAdvised(recent: Significance | null): boolean {
  return recent !== null && recent.status === "random_like" && recent.episodes >= MIN_EPISODES;
}

/** p arrives quantized to 4 significant places; only trailing zeros go. */
export function fmtProb(v: string | null): string {
  return v !== null && toBig(v) !== null ? normalize(v) : "-";
}

/** Observed total against the random median (big.js, no float). */
export function compareObserved(s: Significance): Sign {
  const a = toBig(s.observed_pct);
  const b = toBig(s.random_median_pct);
  return a === null || b === null ? 0 : (a.cmp(b) as Sign);
}
