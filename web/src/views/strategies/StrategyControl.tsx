import { useActions } from "../../actions/ActionsProvider";
import { Identity } from "../../actions/Identity";
import { useActor } from "../../actions/actor";
import type { Fact } from "../../actions/spec";
import { apiU3 } from "../../api/endpointsU3";
import { qk } from "../../api/keys";
import { qkU2 } from "../../api/queriesU2";
import type { Mode } from "../../api/types";
import { fmt } from "../../i18n";
import { u3 } from "../../i18n/u3";
import { Pane } from "../../ui/Pane";

const t = u3.strategy;

interface Props {
  profile: string;
  name: string;
  status: string;
  mode: Mode | null;
}

/**
 * Pause = status `watch` (risk-reducing, one confirm); continue = back to `active` (risk-
 * increasing, typed name), only for a pause made from the web (the daemon checks).
 */
export function StrategyControl({ profile, name, status, mode }: Props) {
  const actions = useActions();
  const actor = useActor(profile);
  const invalidate = [qkU2.strategy(profile, name), qk.strategies(profile), ["u2", "audit", profile]] as const;
  const facts: Fact[] = [
    { label: u3.dialog.profile, value: profile },
    { label: u3.dialog.mode, value: (mode ?? "?").toUpperCase(), tone: mode === "live" ? "danger" : mode === "live_micro" ? "warn" : undefined },
    { label: u3.dialog.strategy, value: `${name} · ${status}` },
  ];
  const pause = () =>
    actions.open({ kind: "strategy-pause", profile, mode, title: fmt(t.titlePause, { name }), effect: fmt(t.effectPause, { name }), facts, confirmLabel: t.pause, run: (a) => apiU3.strategyPause(profile, name, a), invalidate });
  const unpause = () =>
    actions.open({ kind: "strategy-unpause", profile, mode, title: fmt(t.titleUnpause, { name }), effect: fmt(t.effectUnpause, { name }), facts, confirmLabel: t.unpause, run: (a) => apiU3.strategyUnpause(profile, name, a), invalidate });
  return (
    <Pane title={t.control} id="strategy-control">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-[0.25lh]">
        {status === "active" ? (
          <button type="button" className="btn btn-outline-danger" disabled={!actor.canAct} onClick={pause}>
            {t.pause}…
          </button>
        ) : null}
        {status === "watch" ? (
          <button type="button" className="btn" disabled={!actor.canAct} onClick={unpause}>
            {t.unpause}…
          </button>
        ) : null}
        <span className="text-muted">{status === "active" ? t.activeNote : status === "watch" ? t.watchNote : fmt(t.otherNote, { status })}</span>
      </div>
      <Identity actor={actor} className="mt-[0.25lh]" />
    </Pane>
  );
}
