import { useActions } from "../../actions/ActionsProvider";
import type { Actor } from "../../actions/actor";
import type { Mode } from "../../api/types";
import type { Promotion, PromotionStage } from "../../api/typesU5";
import { fmt } from "../../i18n";
import { cannotActText } from "../../i18n/u3";
import { u5 } from "../../i18n/u5";
import { canCommit, stagePhase, type StagePhase } from "../../lib/promotion";
import { clockText, useRemaining } from "../../lib/remaining";
import { fmtDateTime } from "../../lib/time";
import { ModeBadge } from "../../ui/ModeBadge";
import { Pane } from "../../ui/Pane";
import { Empty } from "../../ui/States";
import { Tag } from "../../ui/Tag";
import { cancelSpec, commitSpec } from "./specs";

const t = u5.stage;
const PHASE_TAG = { cooling_off: "warn", ready: "ok", expired: "off" } as const;

function heldText(phase: StagePhase, left: number | null): string | null {
  if (phase === "cooling_off") return fmt(t.heldCooling, { t: clockText(left ?? 0) });
  if (phase === "expired") return t.heldExpired;
  return null;
}

function Countdown({ phase, left }: { phase: StagePhase; left: number | null }) {
  const time = clockText(left ?? 0);
  if (phase === "cooling_off") return <p className="promo-clock m-0" data-testid="stage-countdown">{fmt(t.cooling, { t: time })}</p>;
  if (phase === "ready") return <p className="promo-clock m-0 text-profit" data-testid="stage-countdown">{fmt(t.window, { t: time })}</p>;
  return <p className="m-0 text-warn" data-testid="stage-countdown">{t.expired}</p>;
}

function Stage({ p, stage, receivedAt, actor }: { p: Promotion; stage: PromotionStage; receivedAt: number; actor: Actor }) {
  const actions = useActions();
  const raw = useRemaining(stage.remaining_s, receivedAt);
  const phase = stagePhase(stage, raw);
  // After a cooling-off countdown ends, the window runs until the next refresh brings its length.
  const left = phase === "ready" && stage.state === "cooling_off" ? null : raw;
  const held = heldText(phase, left);
  const disabledWhy = !actor.canAct ? cannotActText(actor.reasonCode) : held;
  return (
    <div data-testid="stage" data-phase={phase}>
      <p className="m-0 flex flex-wrap items-center gap-x-1">
        <Tag kind={PHASE_TAG[phase]} label={t.states[phase]?.slice(0, 4)} />
        <span className="font-bold text-bright">{t.states[phase]}</span>
        <ModeBadge mode={stage.from_mode as Mode} /> → <ModeBadge mode={stage.to_mode as Mode} />
      </p>
      {left === null && phase === "ready" ? <p className="promo-clock m-0 text-profit">{t.states.ready}</p> : <Countdown phase={phase} left={left} />}
      <p className="m-0 text-muted">
        {fmt(t.by, { who: stage.staged_by ?? "-", at: fmtDateTime(stage.created_at) })} · {stage.id}
      </p>
      <div className="mt-[0.25lh] flex flex-wrap items-center gap-x-2 gap-y-[0.25lh]">
        <button type="button" className="btn btn-warn" disabled={!actor.canAct || !canCommit(phase)} aria-describedby="stage-why" onClick={() => actions.open(commitSpec(p, stage, held))}>
          {fmt(t.commit, { mode: stage.to_mode })}
        </button>
        <button type="button" className="btn btn-outline-danger" disabled={!actor.canAct} onClick={() => actions.open(cancelSpec(p, stage))}>
          {t.cancel}
        </button>
        <span id="stage-why" className="text-muted">
          {disabledWhy ?? ""}
        </span>
      </div>
    </div>
  );
}

export function StagePane({ p, receivedAt, actor }: { p: Promotion; receivedAt: number; actor: Actor }) {
  if (!p.next?.applies_here && !p.stage) return null;
  return (
    <Pane title={u5.pane.stage} id="promo-stage">
      {p.stage ? <Stage key={`${p.stage.id}-${receivedAt}`} p={p} stage={p.stage} receivedAt={receivedAt} actor={actor} /> : <Empty>{t.none}</Empty>}
    </Pane>
  );
}
