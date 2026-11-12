/**
 * Confirmation specs of the U5 actions. Promote and commit need the profile name AND the target
 * mode typed (policy `typedMode`); the live band warns about the TARGET mode. Demote reduces
 * risk (profile name typed, no delay); cancelling a stage needs no typing.
 */
import type { QueryKey } from "@tanstack/react-query";
import type { ActionSpec, Fact } from "../../actions/spec";
import { apiU5 } from "../../api/endpointsU5";
import { qk } from "../../api/keys";
import { qkU5 } from "../../api/queriesU5";
import type { Mode } from "../../api/types";
import type { ActionResult } from "../../api/typesU3";
import type { Promotion, PromotionStage } from "../../api/typesU5";
import { fmt } from "../../i18n";
import { u3 } from "../../i18n/u3";
import { u5 } from "../../i18n/u5";
import { durationText, isLiveMode } from "../../lib/promotion";
import { fmtDateTime } from "../../lib/time";

const d = u5.dialog;

const asMode = (m: string | null | undefined): Mode | null => (m === "paper" || m === "shadow" || m === "live_micro" || m === "live" ? m : null);

const invalidateOf = (profile: string): QueryKey[] => [qkU5.all(profile), qk.overview(profile), ["u2", "audit", profile]];

function modeFact(label: string, mode: string | null | undefined): Fact {
  return { label, value: (mode ?? "?").toUpperCase(), tone: mode === "live" ? "danger" : mode === "live_micro" ? "warn" : undefined };
}

export interface PromoteOptions {
  paper: string;
  script: string;
}

export function promoteSpec(p: Promotion, target: string, opt: PromoteOptions): ActionSpec {
  const next = p.next;
  const cool = durationText(next?.delay_s ?? 0);
  const window = durationText(next?.commit_window_s ?? 0);
  return {
    kind: "promote",
    profile: p.profile,
    mode: asMode(p.current_mode),
    bandMode: isLiveMode(target) ? asMode(target) : asMode(p.current_mode),
    confirmMode: target,
    title: fmt(d.titlePromote, { from: p.current_mode ?? "?", to: target }),
    effect: fmt(d.effectPromote, { cool, window }),
    facts: [
      { label: u3.dialog.profile, value: p.profile },
      modeFact(d.from, p.current_mode),
      modeFact(d.target, target),
      ...(opt.paper ? [{ label: d.paper, value: opt.paper }] : []),
    ],
    rules: <p className="m-0 text-muted">{u5.check.noOverride}</p>,
    confirmLabel: d.confirmPromote,
    run: (a) => apiU5.promote(p.profile, target, { paper: opt.paper || undefined, script: opt.script || undefined }, a),
    invalidate: invalidateOf(p.profile),
    describe: (r: ActionResult) => {
      const at = typeof r.result.not_before === "string" ? r.result.not_before : null;
      const delay = typeof r.result.delay_s === "number" ? r.result.delay_s : null;
      return at ? <p className="m-0 text-muted">{fmt(d.stagedLine, { at: fmtDateTime(at), t: durationText(delay ?? 0) })}</p> : null;
    },
  };
}

export function commitSpec(p: Promotion, stage: PromotionStage, held: string | null): ActionSpec {
  return {
    kind: "promote-commit",
    profile: p.profile,
    mode: asMode(p.current_mode),
    bandMode: asMode(stage.to_mode),
    confirmMode: stage.to_mode,
    title: fmt(d.titleCommit, { from: stage.from_mode, to: stage.to_mode }),
    effect: fmt(d.effectCommit, { from: stage.from_mode, to: stage.to_mode }),
    facts: [{ label: u3.dialog.profile, value: p.profile }, modeFact(d.from, stage.from_mode), modeFact(d.target, stage.to_mode), { label: d.stage, value: stage.id }],
    rules: <p className="m-0 text-muted">{u5.check.noOverride}</p>,
    confirmLabel: d.confirmCommit,
    run: (a) => apiU5.commit(p.profile, stage.id, a),
    invalidate: invalidateOf(p.profile),
    held,
  };
}

export function cancelSpec(p: Promotion, stage: PromotionStage): ActionSpec {
  return {
    kind: "promote-cancel",
    profile: p.profile,
    mode: asMode(p.current_mode),
    title: d.titleCancel,
    effect: fmt(d.effectCancel, { id: stage.id }),
    facts: [{ label: u3.dialog.profile, value: p.profile }, modeFact(d.target, stage.to_mode), { label: d.stage, value: stage.id }],
    confirmLabel: d.confirmCancel,
    run: (a) => apiU5.cancel(p.profile, stage.id, a),
    invalidate: invalidateOf(p.profile),
  };
}

export function demoteSpec(p: Promotion, target: string, openPositions: number | null): ActionSpec {
  return {
    kind: "demote",
    profile: p.profile,
    mode: asMode(p.current_mode),
    title: fmt(d.titleDemote, { from: p.current_mode ?? "?", to: target }),
    effect: fmt(d.effectDemote, { to: target }),
    facts: [
      { label: u3.dialog.profile, value: p.profile },
      modeFact(d.from, p.current_mode),
      modeFact(d.target, target),
      ...(openPositions !== null ? [{ label: u3.dialog.positions, value: String(openPositions), tone: openPositions > 0 ? ("warn" as const) : undefined }] : []),
    ],
    rules: <p className="m-0 text-muted">{u5.demote.note}</p>,
    confirmLabel: d.confirmDemote,
    run: (a) => apiU5.demote(p.profile, target, a),
    invalidate: invalidateOf(p.profile),
    // Review M2: a demotion never cancels or speeds up staged setting loosenings; say so.
    describe: (r: ActionResult) => {
      const pending = Array.isArray(r.result.pending_settings) ? r.result.pending_settings.length : 0;
      const warning = typeof r.result.warning === "string" ? r.result.warning : null;
      if (pending === 0 && !warning) return null;
      return (
        <p className="m-0 text-warn" data-testid="demote-pending">
          {fmt(u5.demote.pending, { n: pending })}
          {warning ? <span className="block text-muted">{warning}</span> : null}
        </p>
      );
    },
  };
}
