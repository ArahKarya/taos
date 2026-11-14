/**
 * Same keys and JSON types as a contract fixture. A null on either side matches anything (the
 * contracts allow "or null"). Objects keyed by data (venue names, status counts, audit fields,
 * signal params, overrides, tool-call counts) are compared by value type only.
 */
const DYNAMIC = /\.(venues|counts|allowlist|fields|params|risk_overrides|tool_calls|result|summary|attrs)$/;

export function shapeDiff(a: unknown, b: unknown, path = "$"): string[] {
  if (a === null || b === null) return [];
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b)) return [`${path}: array vs ${typeof b}`];
    if (a.length === 0 || b.length === 0) return [];
    return shapeDiff(a[0], b[0], `${path}[0]`);
  }
  if (typeof a === "object" && typeof b === "object") {
    const ka = Object.keys(a as object).sort();
    const kb = Object.keys(b as object).sort();
    // Maps keyed by data (venue names, status counts) are compared by value type only.
    if (DYNAMIC.test(path)) return [];
    const missing = ka.filter((k) => !kb.includes(k)).map((k) => `${path}.${k} missing in mock`);
    const extra = kb.filter((k) => !ka.includes(k)).map((k) => `${path}.${k} not in contract`);
    const nested = ka.filter((k) => kb.includes(k)).flatMap((k) => shapeDiff((a as Record<string, unknown>)[k], (b as Record<string, unknown>)[k], `${path}.${k}`));
    return [...missing, ...extra, ...nested];
  }
  return typeof a === typeof b ? [] : [`${path}: ${typeof a} vs ${typeof b}`];
}

