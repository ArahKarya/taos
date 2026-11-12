import type { Fact } from "../../actions/spec";
import { qk } from "../../api/keys";
import { qkU4 } from "../../api/queriesU4settings";
import type { Mode } from "../../api/types";
import { u3 } from "../../i18n/u3";

export const short = (hash: string | null | undefined): string => (hash ? `${hash.slice(0, 12)}…` : "-");

export const asMode = (m: string | null | undefined): Mode | null => (m === "paper" || m === "shadow" || m === "live_micro" || m === "live" ? m : null);

/** Profile and mode facts every settings dialog starts with. */
export function baseFacts(profile: string, mode: Mode | null): Fact[] {
  return [
    { label: u3.dialog.profile, value: profile },
    { label: u3.dialog.mode, value: (mode ?? "?").toUpperCase(), tone: mode === "live" ? "danger" : mode === "live_micro" ? "warn" : undefined },
  ];
}

/** Everything a settings/keys/restart action can change on screen. */
export const settingsInvalidate = (profile: string) => [qkU4.settings(profile), qkU4.secrets(profile), qk.overview(profile), ["u2", "audit", profile]] as const;
