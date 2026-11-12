/** "Strategi baru" from a shipped template (U4b): `/strategi/<p>/_baru`. Always a draft. */
import { useId, useState } from "react";
import { useNavigate } from "react-router";
import { useActions } from "../../../actions/ActionsProvider";
import { useActor } from "../../../actions/actor";
import { Identity } from "../../../actions/Identity";
import { useOverview } from "../../../api/queries";
import { useTemplates } from "../../../api/queriesU4strategy";
import { useCurrentProfile } from "../../../app/profile";
import { cannotActText } from "../../../i18n/u3";
import { u4s } from "../../../i18n/u4strategy";
import { validStrategyName } from "../../../lib/editor";
import { Pane } from "../../../ui/Pane";
import { QueryView } from "../../../ui/States";
import { strategyHref } from "../bits";
import { createSpec } from "./specs";

export default function NewStrategy({ profile }: { profile: string }) {
  const q = useTemplates(profile);
  const actor = useActor(profile);
  const actions = useActions();
  const navigate = useNavigate();
  const { pollS } = useCurrentProfile();
  const mode = useOverview(profile, pollS).data?.data.mode ?? null;
  const [template, setTemplate] = useState<string | null>(null);
  const [name, setName] = useState("");
  const ids = { name: useId(), hint: useId() };
  const nameOk = validStrategyName(name);
  const chosen = template ?? q.data?.data[0]?.name ?? null;
  const create = () => {
    if (!chosen || !nameOk) return;
    actions.open(createSpec({ profile, name, mode, status: "draft" }, chosen, () => navigate(strategyHref(profile, name, "edit"))));
  };
  return (
    <Pane title={u4s.newPage.pane} id="new-strategy">
      <form
        className="flex flex-col gap-[0.5lh]"
        onSubmit={(e) => {
          e.preventDefault();
          create();
        }}
      >
        <fieldset className="m-0 min-w-0 border-0 p-0">
          <legend className="text-muted">── {u4s.newPage.templates}</legend>
          <QueryView query={q} lines={2} isEmpty={(d) => d.data.length === 0} empty={u4s.newPage.none}>
            {(d) => (
              <ul className="m-0 list-none p-0">
                {d.data.map((t) => (
                  <li key={t.name}>
                    <label className="template-option">
                      <input type="radio" name="template" value={t.name} checked={chosen === t.name} onChange={() => setTemplate(t.name)} />
                      <span className="font-bold text-bright">{t.name}</span>
                      <span className="min-w-0 text-muted [overflow-wrap:anywhere]">
                        {t.description} · {t.bytes} B
                      </span>
                    </label>
                  </li>
                ))}
              </ul>
            )}
          </QueryView>
        </fieldset>
        <div>
          <label htmlFor={ids.name} className="block text-muted">
            {u4s.newPage.name}
          </label>
          <div className="prompt-field" data-ok={nameOk ? "true" : undefined}>
            <span className="font-bold text-pri" aria-hidden="true">
              &gt;
            </span>
            <input
              id={ids.name}
              className="prompt-input"
              value={name}
              maxLength={64}
              onChange={(e) => setName(e.target.value)}
              autoComplete="off"
              autoCapitalize="none"
              autoCorrect="off"
              spellCheck={false}
              aria-invalid={name.length > 0 && !nameOk}
              aria-describedby={ids.hint}
            />
          </div>
          <p id={ids.hint} className="m-0 text-warn">
            {name.length > 0 && !nameOk ? u4s.newPage.nameBad : ""}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-x-2">
          <button type="submit" className="btn btn-pri" disabled={!actor.canAct || !nameOk || !chosen}>
            {u4s.newPage.create}…
          </button>
          {!actor.canAct ? <span className="text-muted">{cannotActText(actor.reasonCode)}</span> : null}
        </div>
        <p className="m-0 text-muted">{u4s.newPage.note}</p>
        <Identity actor={actor} />
      </form>
    </Pane>
  );
}
