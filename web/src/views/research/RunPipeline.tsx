import { useState } from "react";
import { useActions } from "../../actions/ActionsProvider";
import { Identity } from "../../actions/Identity";
import { useActor } from "../../actions/actor";
import { apiU3 } from "../../api/endpointsU3";
import { qk } from "../../api/keys";
import type { Mode } from "../../api/types";
import { fmt } from "../../i18n";
import { u3 } from "../../i18n/u3";

const t = u3.pipeline;

interface Props {
  profile: string;
  mode: Mode | null;
  names: readonly string[];
  onQueued: (runId: string | null) => void;
}

/** Enqueue one pipeline run (neutral: proposals only, never orders). One confirm. */
export function RunPipeline({ profile, mode, names, onQueued }: Props) {
  const actions = useActions();
  const actor = useActor(profile);
  const [picked, setName] = useState("");
  const name = names.includes(picked) ? picked : (names[0] ?? "");
  const open = () =>
    actions.open({
      kind: "pipeline-run",
      profile,
      mode,
      title: fmt(t.title, { name }),
      effect: fmt(t.effect, { name }),
      facts: [
        { label: u3.dialog.profile, value: profile },
        { label: t.name, value: name },
      ],
      confirmLabel: t.run,
      run: (a) => apiU3.pipelineRun(profile, name, a),
      invalidate: [qk.pipeline(profile), qk.jobs(profile), ["u2", "audit", profile]],
      onDone: (r) => onQueued(typeof r.result.run_id === "string" ? r.result.run_id : null),
    });
  if (names.length === 0) {
    return (
      <p className="m-0 mb-[0.5lh] text-muted">
        {t.none}
      </p>
    );
  }
  return (
    <div className="mb-[0.5lh] flex flex-wrap items-center gap-x-2 gap-y-[0.25lh]">
      {names.length > 1 ? (
        <label className="flex items-center gap-1">
          <span className="text-muted">{t.name}</span>
          <select className="tui-input" value={name} onChange={(e) => setName(e.target.value)}>
            {names.map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
        </label>
      ) : (
        <span className="text-muted">
          {t.name} <span className="text-bright">{name || "-"}</span>
        </span>
      )}
      <button type="button" className="btn" disabled={!actor.canAct || !name} onClick={open}>
        {t.run}…
      </button>
      <Identity actor={actor} />
    </div>
  );
}
