import { useCallback } from "react";
import { useLocation, useNavigate } from "react-router";
import { panelDomId, type PanelId, type Target } from "./terminal";
import { viewHref } from "./views";

/** Moves keyboard focus to a panel of the overview (the panel is a focusable region). */
export function focusPanel(id: PanelId): boolean {
  const el = document.getElementById(panelDomId(id));
  if (!el) return false;
  el.focus({ preventScroll: true });
  el.scrollIntoView({ block: "nearest" });
  return true;
}

/**
 * Follows a command-bar or F-key target. A panel on another screen goes to the overview with the
 * panel's id as the hash; the overview focuses it once rendered. Returns false for `missing`.
 */
export function useTerminalNav(profile: string | null): (target: Target) => boolean {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  return useCallback(
    (target: Target) => {
      if (target.kind === "missing") return false;
      if (target.kind === "view") {
        navigate(viewHref(target.view, profile));
        return true;
      }
      if (pathname === "/" && focusPanel(target.panel)) return true;
      navigate({ pathname: "/", hash: panelDomId(target.panel) });
      return true;
    },
    [navigate, pathname, profile],
  );
}
