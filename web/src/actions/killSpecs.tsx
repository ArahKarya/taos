/**
 * Confirmation specs for the kill switch family (kill, panic, resume). Pure builders: what the
 * dialog states comes from the overview the operator is looking at plus the server's resume rule.
 */
import { qk } from "../api/keys";
import { apiU3 } from "../api/endpointsU3";
import type { Overview } from "../api/types";
import type { ResumeRule } from "../api/typesU3";
import { fmt } from "../i18n";
import { ruleText, u3 } from "../i18n/u3";
import { fmtDateTime } from "../lib/time";
import type { ActionSpec, Fact } from "./spec";

export type KillScope = { scope: "global" } | { scope: "venue"; venue: string };
const d = u3.dialog;

export const killInvalidate = (profile: string) => [qk.overview(profile), qk.kill(profile), qk.risk(profile), ["u3", "action-state", profile], ["u2", "audit", profile]] as const;

function scopeFacts(ov: Overview, target: KillScope): Fact[] {
  const facts: Fact[] = [
    { label: d.profile, value: ov.profile },
    { label: d.mode, value: ov.mode.toUpperCase(), tone: ov.mode === "live" ? "danger" : ov.mode === "live_micro" ? "warn" : undefined },
    { label: d.scope, value: target.scope === "global" ? `global · ${d.allVenues}` : `venue · ${target.venue}` },
  ];
  if (target.scope === "global") facts.push({ label: d.venue, value: ov.venues.map((v) => v.name).join(", ") || "-" });
  facts.push({ label: d.positions, value: String(ov.counts.open_positions), tone: ov.counts.open_positions > 0 ? "warn" : undefined });
  facts.push({ label: d.orders, value: String(ov.counts.open_orders) });
  return facts;
}

const body = (t: KillScope) => (t.scope === "global" ? { scope: "global" as const } : { scope: "venue" as const, venue: t.venue });

export function killSpec(ov: Overview, target: KillScope): ActionSpec {
  const venue = target.scope === "venue" ? target.venue : "";
  return {
    kind: "kill",
    profile: ov.profile,
    mode: ov.mode,
    title: target.scope === "global" ? u3.kill.titleGlobal : fmt(u3.kill.titleVenue, { venue }),
    effect: target.scope === "global" ? u3.kill.effectGlobal : fmt(u3.kill.effectVenue, { venue }),
    facts: scopeFacts(ov, target),
    confirmLabel: u3.kill.confirm,
    run: (args) => apiU3.kill(ov.profile, body(target), args),
    invalidate: killInvalidate(ov.profile),
  };
}

export function panicSpec(ov: Overview, target: KillScope): ActionSpec {
  const venue = target.scope === "venue" ? target.venue : "";
  return {
    kind: "panic",
    profile: ov.profile,
    mode: ov.mode,
    title: target.scope === "global" ? u3.panic.titleGlobal : fmt(u3.panic.titleVenue, { venue }),
    effect: target.scope === "global" ? u3.panic.effectGlobal : fmt(u3.panic.effectVenue, { venue }),
    facts: scopeFacts(ov, target),
    confirmLabel: u3.panic.confirm,
    run: (args) => apiU3.panic(ov.profile, body(target), args),
    invalidate: [...killInvalidate(ov.profile), qk.positions(ov.profile), qk.orders(ov.profile, "open")],
  };
}

/** What the server's resume rule says, as lines; `blocked` is the disabling text or null. */
export function resumeRuleText(rule: ResumeRule | null): { lines: string[]; blocked: string | null } {
  if (!rule) return { lines: [u3.resume.unknownRule], blocked: null };
  const lines: string[] = [];
  if (rule.trigger) lines.push(fmt(u3.resume.trigger, { trigger: rule.trigger }));
  if (rule.allowed) return { lines: [...lines, u3.resume.allowed], blocked: null };
  const head = rule.until ? fmt(u3.resume.blockedUntil, { until: fmtDateTime(rule.until, true) }) : u3.resume.blocked;
  const why = rule.code ? ruleText(rule.code) : null;
  const all = why ? [...lines, why, head] : [...lines, head];
  return { lines: all, blocked: head };
}

export function resumeSpec(ov: Overview, target: KillScope, rule: ResumeRule | null): ActionSpec {
  const venue = target.scope === "venue" ? target.venue : "";
  const r = resumeRuleText(rule);
  return {
    kind: "resume",
    profile: ov.profile,
    mode: ov.mode,
    title: target.scope === "global" ? u3.resume.titleGlobal : fmt(u3.resume.titleVenue, { venue }),
    effect: u3.resume.effect,
    facts: scopeFacts(ov, target),
    rules: r.lines.map((line, i) => (
      <p key={i} className={`m-0 ${r.blocked && i === r.lines.length - 1 ? "text-loss font-bold" : ""}`}>
        {line}
      </p>
    )),
    blockedBy: r.blocked,
    confirmLabel: u3.resume.confirm,
    run: (args) => apiU3.resume(ov.profile, body(target), args),
    invalidate: killInvalidate(ov.profile),
  };
}
