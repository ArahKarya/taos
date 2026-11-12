import { useQuery } from "@tanstack/react-query";
import { actionStateKey, useActions } from "../../actions/ActionsProvider";
import { Identity } from "../../actions/Identity";
import { useActor } from "../../actions/actor";
import type { KillScope } from "../../actions/killSpecs";
import { resumeRuleText } from "../../actions/killSpecs";
import { apiU3 } from "../../api/endpointsU3";
import type { KillLevel, Overview } from "../../api/types";
import type { ResumeRule } from "../../api/typesU3";
import { s } from "../../i18n";
import { u3 } from "../../i18n/u3";
import { Tag } from "../../ui/Tag";

interface Row {
  label: string;
  target: KillScope;
  level: KillLevel | null;
  rule: ResumeRule | null;
}

function rowsOf(ov: Overview, resume: Record<string, ResumeRule> | undefined): Row[] {
  const names = [...new Set([...ov.venues.map((v) => v.name), ...Object.keys(ov.kill_switch.venues)])];
  return [
    { label: s.risk.global, target: { scope: "global" }, level: ov.kill_switch.global, rule: resume?.global ?? null },
    ...names.map((v): Row => ({ label: `${s.risk.venue} ${v}`, target: { scope: "venue", venue: v }, level: ov.kill_switch.venues[v] ?? null, rule: resume?.[v] ?? null })),
  ];
}

/**
 * Kill switch state with its actions per scope. Risk-reducing buttons (kill, panic) come first
 * and are always shown; resume only where something is on, and says what the server's rule is.
 */
export function KillControls({ ov }: { ov: Overview }) {
  const actions = useActions();
  const actor = useActor();
  const st = useQuery({ queryKey: actionStateKey(ov.profile), queryFn: () => apiU3.actionState(ov.profile), refetchInterval: 30_000, enabled: ov.kill_switch.active });
  const rows = rowsOf(ov, st.data?.data.resume);
  const off = !actor.canAct;
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <ul className="m-0 list-none p-0">
        {rows.map((r) => {
          const rule = r.level ? resumeRuleText(r.rule) : null;
          return (
            <li key={r.label} className="flex flex-wrap items-center gap-x-1 gap-y-[0.25lh] border-b border-dashed border-line py-[0.25lh] last:border-b-0" data-testid={`kill-row-${r.target.scope === "global" ? "global" : r.target.venue}`}>
              <span className="w-[16ch] shrink-0 text-muted">{r.label}</span>
              {r.level ? <span className="tag tag-danger">[{r.level.toUpperCase()}]</span> : <Tag kind="off" label="OFF" />}
              <span className="ml-auto flex flex-wrap gap-1">
                {r.level !== "kill" && r.level !== "panic" ? (
                  <button type="button" className="btn btn-sm btn-outline-danger" disabled={off} onClick={() => actions.kill(ov.profile, r.target)}>
                    {u3.kill.button}
                  </button>
                ) : null}
                {r.level !== "panic" ? (
                  <button type="button" className="btn btn-sm btn-outline-danger" disabled={off} onClick={() => actions.panic(ov.profile, r.target)}>
                    {u3.panic.button}
                  </button>
                ) : null}
                {r.level ? (
                  <button type="button" className="btn btn-sm" disabled={off} onClick={() => void actions.resume(ov.profile, r.target)}>
                    {u3.resume.button}…
                  </button>
                ) : null}
              </span>
              {rule && rule.blocked ? <p className="m-0 basis-full text-warn">{rule.lines.join(" · ")}</p> : null}
            </li>
          );
        })}
      </ul>
      <Identity actor={actor} />
    </div>
  );
}
