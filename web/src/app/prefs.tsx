import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

export type Scheme = "system" | "amber" | "green" | "paper";

export interface Prefs {
  scheme: Scheme;
  scanlines: boolean;
  railCollapsed: boolean;
  lastProfile: string | null;
}

const KEY = "taos.ui.prefs";
const DEFAULTS: Prefs = { scheme: "system", scanlines: false, railCollapsed: false, lastProfile: null };

/** UI conveniences only (never the token). Storage may be unavailable; defaults apply then. */
function load(): Prefs {
  try {
    const raw = window.localStorage.getItem(KEY);
    if (!raw) return DEFAULTS;
    const parsed = JSON.parse(raw) as Partial<Prefs>;
    return {
      scheme: ["system", "amber", "green", "paper"].includes(String(parsed.scheme)) ? (parsed.scheme as Scheme) : "system",
      scanlines: parsed.scanlines === true,
      railCollapsed: parsed.railCollapsed === true,
      lastProfile: typeof parsed.lastProfile === "string" ? parsed.lastProfile : null,
    };
  } catch {
    return DEFAULTS;
  }
}

function save(prefs: Prefs): void {
  try {
    window.localStorage.setItem(KEY, JSON.stringify(prefs));
  } catch {
    // Private mode or blocked storage: preferences simply do not persist.
  }
}

export function applyScheme(scheme: Scheme, scanlines: boolean): void {
  const root = document.documentElement;
  if (scheme === "system") root.removeAttribute("data-scheme");
  else root.setAttribute("data-scheme", scheme);
  root.setAttribute("data-scanlines", scanlines ? "on" : "off");
}

export function systemPrefersLight(): boolean {
  return typeof window.matchMedia === "function" && window.matchMedia("(prefers-color-scheme: light)").matches;
}

/** Dark <-> light toggle from whatever is showing now. */
export function toggledScheme(current: Scheme): Scheme {
  const showingLight = current === "paper" || (current === "system" && systemPrefersLight());
  return showingLight ? "amber" : "paper";
}

interface PrefsApi {
  prefs: Prefs;
  update: (patch: Partial<Prefs>) => void;
}

const PrefsContext = createContext<PrefsApi | null>(null);

export function PrefsProvider({ children }: { children: ReactNode }) {
  const [prefs, setPrefs] = useState<Prefs>(load);
  useEffect(() => {
    applyScheme(prefs.scheme, prefs.scanlines);
    save(prefs);
  }, [prefs]);
  const update = useCallback((patch: Partial<Prefs>) => setPrefs((p) => ({ ...p, ...patch })), []);
  const value = useMemo(() => ({ prefs, update }), [prefs, update]);
  return <PrefsContext.Provider value={value}>{children}</PrefsContext.Provider>;
}

export function usePrefs(): PrefsApi {
  const ctx = useContext(PrefsContext);
  if (!ctx) throw new Error("usePrefs outside PrefsProvider");
  return ctx;
}
