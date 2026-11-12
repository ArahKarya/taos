import type { Decision, Fill } from "../api/types";

export type ActivityItem =
  | { kind: "fill"; at: string; profile: string; key: string; fill: Fill }
  | { kind: "decision"; at: string; profile: string; key: string; decision: Decision };

/** Fills and risk decisions of several profiles as one newest-first tail. */
export function mergeActivity(
  sources: readonly { profile: string; fills: readonly Fill[]; decisions: readonly Decision[] }[],
  limit = 14,
): ActivityItem[] {
  const items: ActivityItem[] = [];
  for (const src of sources) {
    for (const fill of src.fills) items.push({ kind: "fill", at: fill.at, profile: src.profile, key: `${src.profile}:f:${fill.id}`, fill });
    for (const decision of src.decisions) {
      items.push({ kind: "decision", at: decision.decided_at, profile: src.profile, key: `${src.profile}:d:${decision.id}`, decision });
    }
  }
  return items.sort((a, b) => Date.parse(b.at) - Date.parse(a.at)).slice(0, limit);
}
