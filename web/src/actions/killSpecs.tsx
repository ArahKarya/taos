/**
 * Confirmation specs for the kill switch family (kill, panic, resume). Pure builders: what the
 * dialog states comes from the overview the operator is looking at, the kill history (which rule
 * set the active kill) and, after the answer, the daemon's `result`.
 */
import { apiU3 } from "../api/endpointsU3";
import { qk } from "../api/keys";
import type { KillEvent, KillSwitch, Overview } from "../api/types";
import type { ActionResult } from "../api/typesU3";
import { fmt } from "../i18n";
import { u3 } from "../i18n/u3";
import { fmtDateTime } from "../lib/time";
import type { ActionSpec, Fact } from "./spec";

/** null = global (resume: global AND every venue, like `taos resume --yes`). */
export type Venue = string | null;
const d = u3.dialog;

export const killInvalidate = (profile: string) =>
  [qk.overview(profile), qk.kill(profile), qk.risk(profile), qk.positions(profile), qk.orders(profile, "open"), ["u2", "audit", profile]] as const;

function facts(ov: Overview, venue: Venue): Fact[] {
  const out: Fact[] = [
    { label: d.profile, value: ov.profile },
    { label: d.mode, value: ov.mode.toUpperCase(), tone: ov.mode === "live" ? "danger" : ov.mode === "live_micro" ? "warn" : undefined },
    { label: d.scope, value: venue === null ? `global · ${d.allVenues}` : `venue · ${venue}` },
  ];
  if (venue === null) out.push({ label: d.venue, value: ov.venues.map((v) => v.name).join(", ") || "-" });
  out.push({ label: d.positions, value: String(ov.counts.open_positions), tone: ov.counts.open_positions > 0 ? "warn" : undefined });
  out.push({ label: d.orders, value: String(ov.counts.open_orders) });
  return out;
}

const num = (v: unknown) => (typeof v === "number" ? v : 0);

export function killSpec(ov: Overview, venue: Venue): ActionSpec {
  return {
    kind: "kill",
    profile: ov.profile,
    mode: ov.mode,
    title: venue === null ? u3.kill.titleGlobal : fmt(u3.kill.titleVenue, { venue }),
    effect: venue === null ? u3.kill.effectGlobal : fmt(u3.kill.effectVenue, { venue }),
    facts: facts(ov, venue),
    confirmLabel: u3.kill.confirm,
    run: (args) => apiU3.kill(ov.profile, venue, args),
    invalidate: killInvalidate(ov.profile),
    describe: (r) => <p className="m-0 text-muted">{fmt(u3.kill.cancelled, { n: num(r.result.cancelled) })}</p>,
  };
}

/** Panic outcome: positions that could not be closed stay open with their stops — say it loudly. */
export function describePanic(r: ActionResult) {
  const remaining = num(r.result.remaining_positions);
  return (
    <>
      <p className="m-0 text-muted">{fmt(u3.panic.done, { cancelled: num(r.result.cancelled), closed: num(r.result.closed) })}</p>
      {remaining > 0 ? (
        <p className="m-0 font-bold" data-testid="panic-remaining">
          <span className="tag tag-danger">[CRIT]</span> {fmt(u3.panic.remaining, { n: remaining })}
        </p>
      ) : null}
    </>
  );
}

export function panicSpec(ov: Overview, venue: Venue): ActionSpec {
  return {
    kind: "panic",
    profile: ov.profile,
    mode: ov.mode,
    title: venue === null ? u3.panic.titleGlobal : fmt(u3.panic.titleVenue, { venue }),
    effect: venue === null ? u3.panic.effectGlobal : fmt(u3.panic.effectVenue, { venue }),
    facts: facts(ov, venue),
    confirmLabel: u3.panic.confirm,
    run: (args) => apiU3.panic(ov.profile, venue, args),
    invalidate: killInvalidate(ov.profile),
    describe: describePanic,
  };
}

/** The newest "on" event for this scope (null venue = global), i.e. what set the active kill. */
export function activeTrigger(kills: readonly KillEvent[], venue: Venue): KillEvent | null {
  const ev = kills.find((k) => (venue === null ? k.scope === "global" : k.scope === "venue" && k.venue === venue));
  return ev && ev.action === "on" ? ev : null;
}

export const isLossLimit = (trigger: string | null | undefined) => trigger === "R15" || trigger === "R16";

function levelsText(s: { global: unknown; venues: unknown }): string {
  const parts: string[] = [];
  if (typeof s.global === "string") parts.push(`global ${s.global}`);
  if (s.venues && typeof s.venues === "object") for (const [v, l] of Object.entries(s.venues as Record<string, unknown>)) parts.push(`${v} ${String(l)}`);
  return parts.join(", ");
}

export function describeResume(r: ActionResult) {
  const still = r.result.still_active as { global: unknown; venues: unknown } | undefined;
  const stillText = still ? levelsText(still) : "";
  return (
    <>
      {r.result_code === "nothing_to_resume" ? <p className="m-0 text-muted">{u3.resume.nothing}</p> : null}
      {r.result.loss_limit_trip === true ? (
        <p className="m-0" data-testid="loss-limit-note">
          <span className="tag tag-warn">[WARN]</span> {u3.resume.lossCleared}
        </p>
      ) : null}
      {stillText ? <p className="m-0 text-warn">{fmt(u3.resume.stillActive, { what: stillText })}</p> : null}
    </>
  );
}

export function resumeSpec(ov: Overview, venue: Venue, trigger: KillEvent | null): ActionSpec {
  const rules = [
    trigger ? fmt(u3.resume.trigger, { trigger: trigger.trigger, at: fmtDateTime(trigger.at) }) : null,
    isLossLimit(trigger?.trigger) ? u3.resume.lossRule : u3.resume.cliRule,
  ].filter((x): x is string => x !== null);
  return {
    kind: "resume",
    profile: ov.profile,
    mode: ov.mode,
    title: venue === null ? u3.resume.titleGlobal : fmt(u3.resume.titleVenue, { venue }),
    effect: venue === null ? u3.resume.effectGlobal : fmt(u3.resume.effectVenue, { venue }),
    facts: facts(ov, venue),
    rules: rules.map((line, i) => (
      <p key={i} className={`m-0 ${isLossLimit(trigger?.trigger) && i === rules.length - 1 ? "text-warn" : ""}`}>
        {line}
      </p>
    )),
    confirmLabel: u3.resume.confirm,
    run: (args) => apiU3.resume(ov.profile, venue, args),
    invalidate: killInvalidate(ov.profile),
    describe: describeResume,
  };
}

/** Which scopes have something to resume. */
export function levelOf(kill: KillSwitch, venue: Venue): string | null {
  return venue === null ? kill.global : (kill.venues[venue] ?? null);
}
