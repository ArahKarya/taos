/** Q1 reads: live significance of a strategy (docs/specs/Q1-significance.md §3.3). */
import { get } from "./client";
import type { StrategySignificance } from "./typesQ1";

const p = (profile: string) => `/profiles/${encodeURIComponent(profile)}`;

export const apiQ1 = {
  significance: (profile: string, name: string) => get<StrategySignificance>(`${p(profile)}/strategies/${encodeURIComponent(name)}/significance`),
};
