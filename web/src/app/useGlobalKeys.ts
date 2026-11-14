import { useEffect, useRef } from "react";

export interface KeyActions {
  view: (digit: string) => void;
  goto: (letter: string) => void;
  palette: () => void;
  profile: () => void;
  help: () => void;
  theme: () => void;
  filter: () => void;
  rail: () => void;
  /** Shift+K: kill switch confirmation for the current profile. */
  kill: () => void;
  /** F1..F10 ("F1"): overview panels, backtest, log. Ignored while typing, like every key here. */
  fkey: (key: string) => void;
}

export function isTypingTarget(el: EventTarget | null): boolean {
  if (!(el instanceof HTMLElement)) return false;
  const tag = el.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || el.isContentEditable;
}

const G_TIMEOUT_MS = 1200;

/** TUI-style single-key shortcuts; ignored while typing or while a modal dialog is open. */
export function useGlobalKeys(actions: KeyActions): void {
  const ref = useRef(actions);
  useEffect(() => {
    ref.current = actions;
  });

  useEffect(() => {
    let gPending = 0;
    const onKey = (e: KeyboardEvent) => {
      const a = ref.current;
      // Never open the palette over an open modal (an action confirmation, help, the palette).
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k" && !document.querySelector("dialog[open]")) {
        e.preventDefault();
        a.palette();
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return;
      if (isTypingTarget(e.target) || document.querySelector("dialog[open]")) return;
      if (gPending && Date.now() - gPending < G_TIMEOUT_MS) {
        gPending = 0;
        a.goto(e.key.toLowerCase());
        e.preventDefault();
        return;
      }
      gPending = 0;
      const handled = dispatch(e.key, a, () => {
        gPending = Date.now();
      });
      if (handled) e.preventDefault();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}

function dispatch(key: string, a: KeyActions, startG: () => void): boolean {
  if (/^[0-9]$/.test(key)) {
    a.view(key);
    return true;
  }
  if (/^F([1-9]|10)$/.test(key)) {
    a.fkey(key);
    return true;
  }
  switch (key) {
    case "g":
      startG();
      return true;
    case "m": // Monitor Live (no digit left)
      a.goto("m");
      return true;
    case "?":
      a.help();
      return true;
    case "t":
      a.theme();
      return true;
    case "p":
      a.profile();
      return true;
    case "/":
      a.filter();
      return true;
    case "[":
      a.rail();
      return true;
    case "K":
      a.kill();
      return true;
    default:
      return false;
  }
}
