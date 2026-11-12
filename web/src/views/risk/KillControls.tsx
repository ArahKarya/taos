import { useActions } from "../../actions/ActionsProvider";
import { Identity } from "../../actions/Identity";
import { useActor } from "../../actions/actor";
import { activeTrigger, isLossLimit, type Venue } from "../../actions/killSpecs";
import { useKillHistory } from "../../api/queries";
import type { KillLevel, Overview } from "../../api/types";
import { checkName, s } from "../../i18n";
import { u3 } from "../../i18n/u3";
import { Tag } from "../../ui/Tag";

interface Row {
  label: string;
  venue: Venue;
  level: KillLevel | null;
}

function rowsOf(ov: Overview): Row[] {
  const names = [...new Set([...ov.venues.map((v) => v.name), ...Object.keys(ov.kill_switch.venues)])];
  return [{ label: s.risk.global, venue: null, level: ov.kill_switch.global }, ...names.map((v): Row => ({ label: `${s.risk.venue} ${v}`, venue: v, level: ov.kill_switch.venues[v] ?? null }))];
}

/**
 * Kill switch state with its actions per scope. Risk-reducing buttons (kill, panic) are always
 * there; resume only where something is on (global resume also clears every venue, like the
 * CLI), with the rule that set the kill (R15/R16 loss limit) spelled out.
 */
export function KillControls({ ov }: { ov: Overview }) {
  const actions = useActions();
  const actor = useActor(ov.profile);
  const history = useKillHistory(ov.profile);
  const kills = history.data?.pages.flatMap((p) => p.items) ?? [];
  const off = !actor.canAct;
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <ul className="m-0 list-none p-0">
        {rowsOf(ov).map((r) => {
          const trigger = r.level ? activeTrigger(kills, r.venue) : null;
          const resumable = r.venue === null ? ov.kill_switch.active : r.level !== null;
          return (
            <li key={r.label} className="flex flex-wrap items-center gap-x-1 gap-y-[0.25lh] border-b border-dashed border-line py-[0.25lh] last:border-b-0" data-testid={`kill-row-${r.venue ?? "global"}`}>
              <span className="w-[16ch] shrink-0 text-muted">{r.label}</span>
              {r.level ? <span className="tag tag-danger">[{r.level.toUpperCase()}]</span> : <Tag kind="off" label="OFF" />}
              {trigger ? (
                <span className={isLossLimit(trigger.trigger) ? "text-pri" : "text-muted"}>
                  {trigger.trigger}
                  {checkName(trigger.trigger) ? ` ${checkName(trigger.trigger)}` : ""}
                </span>
              ) : null}
              <span className="ml-auto flex flex-wrap gap-1">
                {r.level === null ? (
                  <button type="button" className="btn btn-sm btn-outline-danger" disabled={off} onClick={() => actions.kill(ov.profile, r.venue)}>
                    {u3.kill.button}
                  </button>
                ) : null}
                {r.level !== "panic" ? (
                  <button type="button" className="btn btn-sm btn-outline-danger" disabled={off} onClick={() => actions.panic(ov.profile, r.venue)}>
                    {u3.panic.button}
                  </button>
                ) : null}
                {resumable ? (
                  <button type="button" className="btn btn-sm" disabled={off} onClick={() => void actions.resume(ov.profile, r.venue)}>
                    {u3.resume.button}…
                  </button>
                ) : null}
              </span>
              {trigger && isLossLimit(trigger.trigger) ? <p className="m-0 basis-full text-warn">{u3.resume.lossRule}</p> : null}
            </li>
          );
        })}
      </ul>
      <Identity actor={actor} />
    </div>
  );
}
