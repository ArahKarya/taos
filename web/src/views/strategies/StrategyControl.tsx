import { useActions } from "../../actions/ActionsProvider";
import { Identity } from "../../actions/Identity";
import { useActor } from "../../actions/actor";
import type { Fact } from "../../actions/spec";
import { apiU3 } from "../../api/endpointsU3";
import { qk } from "../../api/keys";
import { qkU2 } from "../../api/queriesU2";
import { useActionState } from "../../api/queriesU3";
import type { Mode } from "../../api/types";
import { fmt } from "../../i18n";
import { u3 } from "../../i18n/u3";
import { Pane } from "../../ui/Pane";
import { Tag } from "../../ui/Tag";

const t = u3.strategy;

interface Props {
  profile: string;
  name: string;
  status: string;
  mode: Mode | null;
}

/** Pause (risk-reducing, one confirm) / continue (risk-increasing: typed name + reason). */
export function StrategyControl({ profile, name, status, mode }: Props) {
  const actions = useActions();
  const actor = useActor();
  const st = useActionState(profile);
  const paused = st.data?.data.paused_strategies?.includes(name) ?? false;
  const invalidate = [qkU2.strategy(profile, name), qk.strategies(profile), ["u3", "action-state", profile], ["u2", "audit", profile]] as const;
  const facts: Fact[] = [
    { label: u3.dialog.profile, value: profile },
    { label: u3.dialog.mode, value: (mode ?? "?").toUpperCase(), tone: mode === "live" ? "danger" : mode === "live_micro" ? "warn" : undefined },
    { label: u3.dialog.strategy, value: `${name} · ${status}` },
  ];
  const pause = () =>
    actions.open({ kind: "strategy_pause", profile, mode, title: fmt(t.titlePause, { name }), effect: fmt(t.effectPause, { name }), facts, confirmLabel: t.pause, run: (a) => apiU3.strategyPause(profile, name, a), invalidate });
  const resume = () =>
    actions.open({ kind: "strategy_resume", profile, mode, title: fmt(t.titleResume, { name }), effect: fmt(t.effectResume, { name }), facts, confirmLabel: t.resume, run: (a) => apiU3.strategyResume(profile, name, a), invalidate });
  const disabled = !actor.canAct || st.isPending;
  return (
    <Pane title={t.control} id="strategy-control" aside={paused ? <Tag kind="warn" label={t.paused.toUpperCase()} /> : null}>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-[0.25lh]">
        {paused ? (
          <button type="button" className="btn" disabled={disabled} onClick={resume}>
            {t.resume}…
          </button>
        ) : (
          <button type="button" className="btn btn-outline-danger" disabled={disabled} onClick={pause}>
            {t.pause}…
          </button>
        )}
        <span className="text-muted">{paused ? t.pausedNote : t.runningNote}</span>
      </div>
      <Identity actor={actor} className="mt-[0.25lh]" />
    </Pane>
  );
}
