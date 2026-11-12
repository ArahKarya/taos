import { useActions } from "../../actions/ActionsProvider";
import { useActor } from "../../actions/actor";
import { apiU4 } from "../../api/endpointsU4";
import type { Settings, StagedChange } from "../../api/typesU4";
import { fmt } from "../../i18n";
import { fieldLabel, u4 } from "../../i18n/u4settings";
import { clockText, useRemaining } from "../../lib/remaining";
import { valueText } from "../../lib/settings";
import { fmtDateTime } from "../../lib/time";
import { Pane } from "../../ui/Pane";
import { Empty, NotAvailable } from "../../ui/States";
import { asMode, baseFacts, settingsInvalidate } from "./common";

const t = u4.staged;

interface RowProps {
  profile: string;
  settings: Settings;
  row: StagedChange;
  receivedAt: number;
  label: string;
}

function StagedRow({ profile, settings, row, receivedAt, label }: RowProps) {
  const left = useRemaining(row.remaining_s, receivedAt);
  const actions = useActions();
  const actor = useActor(profile);
  const mode = asMode(settings.mode);
  const value = valueText(row.value);
  const cancel = () =>
    actions.open({
      kind: "settings-cancel",
      profile,
      mode,
      title: fmt(t.titleCancel, { path: label }),
      effect: fmt(t.effectCancel, { path: row.path, value, old: valueText(row.old) }),
      facts: [...baseFacts(profile, mode), { label: "id", value: row.id }],
      confirmLabel: t.cancelConfirm,
      run: (a) => apiU4.settingsCancel(profile, row.id, a),
      invalidate: settingsInvalidate(profile),
    });
  return (
    <li className="grid grid-cols-[minmax(0,1fr)_auto] items-start gap-x-2" data-testid="staged-row">
      <span className="min-w-0">
        <span className="font-bold text-bright">{label}</span> <span className="text-muted">{row.path}</span>
        <span className="block">
          {valueText(row.old)} → <span className="text-warn">{value}</span> <span className="text-muted">· {fmt(t.by, { who: row.login ?? "-" })} · {fmtDateTime(row.created_at)}</span>
        </span>
        <span className="block">
          {left !== null && left > 0 ? (
            <>
              <span className="text-muted">{t.due} </span>
              <span className="font-bold text-warn" data-testid="staged-countdown">
                {clockText(left)}
              </span>
            </>
          ) : (
            <span className="text-warn">{t.dueNow}</span>
          )}
        </span>
      </span>
      <button type="button" className="btn btn-sm" disabled={!actor.canAct} onClick={cancel}>
        {t.cancel}…
      </button>
    </li>
  );
}

export function StagedPane({ profile, settings, receivedAt }: { profile: string; settings: Settings; receivedAt: number }) {
  const labels = new Map(settings.sections.flatMap((s) => s.fields).map((f) => [f.path, fieldLabel(f.path, f.label)]));
  return (
    <Pane title={t.pane} id="staged" aside={settings.staged.length > 0 ? <span className="text-warn">{settings.staged.length}</span> : null}>
      {!settings.staged_available ? (
        <NotAvailable>{t.na}</NotAvailable>
      ) : settings.staged.length === 0 ? (
        <Empty>{t.none}</Empty>
      ) : (
        <ul className="records m-0 list-none p-0">
          {settings.staged.map((row) => (
            <StagedRow key={row.id} profile={profile} settings={settings} row={row} receivedAt={receivedAt} label={labels.get(row.path) ?? row.path} />
          ))}
        </ul>
      )}
      <p className="m-0 mt-[0.25lh] text-muted">{fmt(t.note, { min: Math.round(settings.loosen_delay_s / 60) })}</p>
    </Pane>
  );
}
