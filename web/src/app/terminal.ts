/**
 * Terminal-style overview, pure parts: the eight numbered panels (order, grid span, F-key), the
 * command words of the command bar, and what each F-key opens. Kept free of React so the rules
 * (panel order, "the grid never leaves an empty cell", command parsing) are unit-tested directly.
 */
import { term } from "../i18n/term";
import { VIEWS, type ViewDef } from "./views";

export type PanelId = "akun" | "risiko" | "pasar" | "strategi" | "autopilot" | "order" | "keputusan" | "llm";

export interface PanelDef {
  id: PanelId;
  /** 1-based number shown as `1)` and bound to F1..F8. */
  n: number;
  /** Columns taken from the tablet layout up (2 = a full tablet row, half a desktop row). */
  span: 1 | 2;
}

/**
 * Desktop (4 columns): Akun · Risiko · Pasar(2) / Strategi(2) · Autopilot · Order /
 * Keputusan(2) · LLM(2). Tablet (2 columns) and phone (1 column) fill every row too; see
 * `fillsEveryRow`, which the tests run at all three widths.
 */
export const PANELS: readonly PanelDef[] = [
  { id: "akun", n: 1, span: 1 },
  { id: "risiko", n: 2, span: 1 },
  { id: "pasar", n: 3, span: 2 },
  { id: "strategi", n: 4, span: 2 },
  { id: "autopilot", n: 5, span: 1 },
  { id: "order", n: 6, span: 1 },
  { id: "keputusan", n: 7, span: 2 },
  { id: "llm", n: 8, span: 2 },
];

export const panelDomId = (id: PanelId): string => `panel-${id}`;

/** Grid classes per span: one column on a phone (< 640 px), `span` columns from `sm` (tablet) up. */
export const SPAN_CLASS: Record<1 | 2, string> = { 1: "col-span-1", 2: "col-span-1 sm:col-span-2" };
export const GRID_CLASS = "grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4";

/** True when placing the panels in order (no reordering, like CSS grid without `dense`) leaves no hole. */
export function fillsEveryRow(panels: readonly PanelDef[], columns: number): boolean {
  let used = 0;
  for (const p of panels) {
    const span = Math.min(p.span, columns);
    if (used + span > columns) {
      if (used !== columns) return false; // the panel wraps and leaves the rest of the row empty
      used = 0;
    }
    used += span;
    if (used === columns) used = 0;
  }
  return used === 0;
}

/** Where a command or F-key leads: a panel of the overview, or another screen. */
export type Target =
  | { kind: "panel"; panel: PanelId }
  | { kind: "view"; view: ViewDef }
  | { kind: "missing"; message: string };

const PANEL_WORDS: Record<string, PanelId> = {
  AKUN: "akun",
  ACC: "akun",
  EQ: "akun",
  RISK: "risiko",
  RISIKO: "risiko",
  BTC: "pasar",
  PASAR: "pasar",
  MKT: "pasar",
  STRAT: "strategi",
  STRATEGI: "strategi",
  AP: "autopilot",
  AUTOPILOT: "autopilot",
  ORDER: "order",
  POS: "order",
  DEC: "keputusan",
  KEP: "keputusan",
  LLM: "llm",
};

/** Screen commands by the id of their view; `MON` resolves only once a `monitor` view exists. */
const VIEW_WORDS: Record<string, string> = {
  LOG: "logs",
  BT: "strategies",
  MON: "monitor",
  REV: "review",
  REG: "regime",
  DATA: "data",
  TRADE: "trading",
  SYS: "system",
  AUDIT: "audit",
  SET: "settings",
};

/** The words listed in the "unknown command" hint, in a stable order. */
export const COMMAND_WORDS: readonly string[] = ["AKUN", "RISK", "BTC", "STRAT", "AP", "ORDER", "DEC", "LLM", "LOG", "BT", "MON", "REV", "REG", "DATA"];

function findView(id: string, views: readonly ViewDef[]): ViewDef | undefined {
  return views.find((v) => (v.id as string) === id);
}

/** `"btc <go>"` → `"BTC"`: upper case, the trailing `<GO>` / `GO` key word dropped. */
export function normalizeCommand(raw: string): string {
  return raw
    .trim()
    .toUpperCase()
    .replace(/\s*(<GO>|GO)$/, "")
    .trim();
}

/** null = unknown command (the caller shows the hint). */
export function resolveCommand(raw: string, views: readonly ViewDef[] = VIEWS): Target | null {
  const word = normalizeCommand(raw);
  const panel = PANEL_WORDS[word];
  if (panel) return { kind: "panel", panel };
  const viewId = VIEW_WORDS[word];
  if (!viewId) return null;
  const view = findView(viewId, views);
  if (view) return { kind: "view", view };
  return { kind: "missing", message: viewId === "monitor" ? term.cmd.noMonitor : term.cmd.noProfile };
}

/** F1..F8 = panels 1..8, F9 = backtest (Strategi, where a backtest is started per strategy), F10 = Log. */
export function fkeyTarget(key: string, views: readonly ViewDef[] = VIEWS): Target | null {
  const m = /^F(\d{1,2})$/.exec(key);
  if (!m) return null;
  const n = Number(m[1]);
  const panel = PANELS.find((p) => p.n === n);
  if (panel) return { kind: "panel", panel: panel.id };
  if (n === 9) return resolveCommand("BT", views);
  if (n === 10) return resolveCommand("LOG", views);
  return null;
}

export interface FKeyButton {
  key: string;
  label: string;
}

/** The footer's function-key buttons, F1..F10. */
export const FKEYS: readonly FKeyButton[] = [
  ...PANELS.map((p) => ({ key: `F${p.n}`, label: (term.panels[p.id] ?? p.id).toUpperCase() })),
  { key: "F9", label: term.screens.backtest?.toUpperCase() ?? "BACKTEST" },
  { key: "F10", label: term.screens.log?.toUpperCase() ?? "LOG" },
];
