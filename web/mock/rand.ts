import Big from "big.js";

/** Deterministic PRNG so mock data (and screenshots) are stable between runs. */
export function rng(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** A random decimal string in [-scale, scale] with `dp` decimals, built without float money math. */
export function jitter(r: () => number, scale: string, dp: number): Big {
  const unit = Math.round((r() * 2 - 1) * 10 ** dp);
  return new Big(scale).times(unit).div(10 ** dp);
}

export function iso(ms: number): string {
  return new Date(ms).toISOString().replace(/\.\d{3}Z$/, "Z");
}

export function dec(n: Big, dp?: number): string {
  const s = dp === undefined ? n.toFixed() : n.round(dp, 2).toFixed(dp);
  return s.includes(".") ? s.replace(/\.?0+$/, "") || "0" : s;
}
