import { u2 } from "../../i18n/u2";
import { Tag, type TagKind } from "../../ui/Tag";

export const STATUS_TAG: Record<string, TagKind> = { active: "ok", watch: "warn", draft: "skip", archived: "off" };

/** Strategy status as a 6-cell tag; the word carries the meaning, not the colour. */
export function StatusTag({ status }: { status: string }) {
  return <Tag kind={STATUS_TAG[status] ?? "info"} label={(u2.strategies.status[status] ?? status.toUpperCase()).slice(0, 5)} />;
}

export function strategyHref(profile: string, name: string, tab?: "edit" | "versi"): string {
  return `/strategi/${encodeURIComponent(profile)}/${encodeURIComponent(name)}${tab ? `/${tab}` : ""}`;
}

/** `_baru` cannot clash with a strategy: names are `[a-z0-9][a-z0-9-]*`. */
export const NEW_STRATEGY = "_baru";
