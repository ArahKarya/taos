import { s } from "../i18n";
import { mon } from "../i18n/monitor";
import { dat } from "../i18n/data";
import { rev } from "../i18n/review";

export type ViewId = "overview" | "trading" | "risk" | "system" | "strategies" | "agents" | "research" | "settings" | "audit" | "logs" | "monitor" | "review" | "regime" | "data";

export interface ViewDef {
  id: ViewId;
  label: string;
  /** Digit hotkey; `g` + letter is the mnemonic alternative. */
  key: string;
  letter: string;
  path: string;
  perProfile: boolean;
  soon: boolean;
  /** One of the four bottom tabs on a phone (the rest live behind "Lainnya"). */
  tab?: boolean;
}

export const VIEWS: readonly ViewDef[] = [
  { id: "overview", label: s.nav.overview, key: "1", letter: "b", path: "/", perProfile: false, soon: false, tab: true },
  { id: "trading", label: s.nav.trading, key: "2", letter: "t", path: "/trading", perProfile: true, soon: false, tab: true },
  { id: "risk", label: s.nav.risk, key: "3", letter: "r", path: "/risiko", perProfile: true, soon: false, tab: true },
  { id: "system", label: s.nav.system, key: "4", letter: "s", path: "/sistem", perProfile: true, soon: false, tab: true },
  { id: "strategies", label: s.nav.strategies, key: "5", letter: "g", path: "/strategi", perProfile: true, soon: false },
  { id: "agents", label: s.nav.agents, key: "6", letter: "a", path: "/agent", perProfile: true, soon: false },
  { id: "research", label: s.nav.research, key: "7", letter: "p", path: "/riset", perProfile: true, soon: false },
  { id: "settings", label: s.nav.settings, key: "8", letter: "e", path: "/pengaturan", perProfile: true, soon: false },
  { id: "audit", label: s.nav.audit, key: "9", letter: "u", path: "/audit", perProfile: true, soon: false },
  { id: "logs", label: s.nav.logs, key: "0", letter: "l", path: "/log", perProfile: true, soon: false },
  // Monitor Live: no digit left, so `m` (also `g m`) is both its hotkey and its mnemonic.
  { id: "monitor", label: mon.nav, key: "m", letter: "m", path: "/monitor", perProfile: true, soon: false },
  // Read-only operator screens (REV / REG in the command bar): `g v` and `g x`.
  { id: "review", label: rev.navReview, key: "v", letter: "v", path: "/tinjau", perProfile: true, soon: false },
  { id: "regime", label: rev.navRegime, key: "x", letter: "x", path: "/regime", perProfile: true, soon: false },
  // Data Hub coverage (DATA in the command bar): `d` (also `g d`).
  { id: "data", label: dat.nav, key: "d", letter: "d", path: "/data", perProfile: true, soon: false },
];

export function viewHref(view: ViewDef, profile: string | null): string {
  if (view.perProfile && profile) return `${view.path}/${encodeURIComponent(profile)}`;
  return view.path;
}

export function viewForPath(pathname: string): ViewDef {
  const first = `/${pathname.split("/").filter(Boolean)[0] ?? ""}`;
  return VIEWS.find((v) => v.path === first) ?? (VIEWS[0] as ViewDef);
}

export function profileFromPath(pathname: string): string | null {
  const parts = pathname.split("/").filter(Boolean);
  const view = viewForPath(pathname);
  if (!view.perProfile || parts.length < 2) return null;
  try {
    return decodeURIComponent(parts[1] as string);
  } catch {
    return null;
  }
}
