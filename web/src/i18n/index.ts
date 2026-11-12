import { id } from "./id";

export const s = id;

/** Fills `{name}` placeholders. */
export function fmt(template: string, vars: Record<string, string | number>): string {
  return template.replace(/\{(\w+)\}/g, (match, key: string) => (key in vars ? String(vars[key]) : match));
}

export function checkName(check: string): string {
  return id.checkNames[check] ?? "";
}

/** "R9" -> "R09" so a checklist column stays aligned. */
export function padCheck(check: string): string {
  const m = /^R(\d+)$/.exec(check);
  return m?.[1] ? `R${m[1].padStart(2, "0")}` : check;
}
