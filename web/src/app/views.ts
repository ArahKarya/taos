import { s } from "../i18n";

export type ViewId = "overview" | "trading" | "risk" | "system" | "strategies" | "agents" | "research" | "settings" | "audit";

export interface ViewDef {
  id: ViewId;
  label: string;
  /** Digit hotkey; `g` + letter is the mnemonic alternative. */
  key: string;
  letter: string;
  path: string;
  perProfile: boolean;
  soon: boolean;
}

export const VIEWS: readonly ViewDef[] = [
  { id: "overview", label: s.nav.overview, key: "1", letter: "b", path: "/", perProfile: false, soon: false },
  { id: "trading", label: s.nav.trading, key: "2", letter: "t", path: "/trading", perProfile: true, soon: false },
  { id: "risk", label: s.nav.risk, key: "3", letter: "r", path: "/risiko", perProfile: true, soon: false },
  { id: "system", label: s.nav.system, key: "4", letter: "s", path: "/sistem", perProfile: true, soon: false },
  { id: "strategies", label: s.nav.strategies, key: "5", letter: "g", path: "/strategi", perProfile: false, soon: true },
  { id: "agents", label: s.nav.agents, key: "6", letter: "a", path: "/agent", perProfile: false, soon: true },
  { id: "research", label: s.nav.research, key: "7", letter: "p", path: "/riset", perProfile: false, soon: true },
  { id: "settings", label: s.nav.settings, key: "8", letter: "e", path: "/pengaturan", perProfile: false, soon: true },
  { id: "audit", label: s.nav.audit, key: "9", letter: "u", path: "/audit", perProfile: false, soon: true },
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
