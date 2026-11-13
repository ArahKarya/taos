import type { ActionSpec } from "../../actions/spec";
import type { ApiError } from "../../api/client";
import { apiU4 } from "../../api/endpointsU4";
import type { ActionResult } from "../../api/typesU3";
import type { AppliedChange, Settings } from "../../api/typesU4";
import { fmt } from "../../i18n";
import { a1 } from "../../i18n/a1";
import { fieldLabel, u4 } from "../../i18n/u4settings";
import { groupDiff, valueText, type DiffRow, type Patch } from "../../lib/settings";
import { fmtDateTime } from "../../lib/time";
import { AUTOPILOT_ENABLED, enablesAutopilot } from "../../lib/autopilot";
import { AutopilotReviewWarning } from "./AutopilotDanger";
import { asMode, baseFacts, settingsInvalidate, short } from "./common";

const r = u4.review;

function Row({ row, delayMin }: { row: DiffRow; delayMin: number }) {
  const label = fieldLabel(row.path, row.field.label);
  const change = row.added ? `+ ${row.added.join(", ")}` : row.removed ? `− ${row.removed.join(", ")}` : `${valueText(row.old)} → ${valueText(row.new)}`;
  return (
    <li className="grid grid-cols-[minmax(0,1fr)] gap-x-1 sm:grid-cols-[minmax(0,1fr)_auto]" data-testid="review-row" data-direction={row.direction}>
      <span className="min-w-0 [overflow-wrap:anywhere]">
        <span className="text-bright">{label}</span>{" "}
        <span>{change}</span>
      </span>
      <span className={row.staged ? "font-bold text-warn" : "text-muted"}>{row.staged ? fmt(r.staged, { min: delayMin }) : r.now}</span>
    </li>
  );
}

function Group({ title, rows, tone, delayMin }: { title: string; rows: readonly DiffRow[]; tone: string; delayMin: number }) {
  if (rows.length === 0) return null;
  return (
    <section className="mb-[0.25lh]" data-testid={`review-${title}`}>
      <h4 className={`m-0 text-[1em] ${tone}`}>
        ── {title} ({rows.length})
      </h4>
      <ul className="m-0 list-none p-0 pl-[2ch]">
        {rows.map((row) => (
          <Row key={`${row.path}:${row.direction}`} row={row} delayMin={delayMin} />
        ))}
      </ul>
    </section>
  );
}

/** The review step: grouped diff, the delay rule, restart and comments warnings. */
export function ReviewDetail({ settings, patch }: { settings: Settings; patch: Patch }) {
  const g = groupDiff(patch.rows);
  const delayMin = Math.round(settings.loosen_delay_s / 60);
  const anyStaged = patch.rows.some((x) => x.staged);
  const enabling = enablesAutopilot(patch.changes, patch.rows.find((x) => x.path === AUTOPILOT_ENABLED)?.old);
  return (
    <div>
      {enabling ? <AutopilotReviewWarning mode={asMode(settings.mode)} /> : null}
      <Group title={r.tightens} rows={g.tightens} tone="text-profit" delayMin={delayMin} />
      <Group title={r.loosens} rows={g.loosens} tone="text-warn" delayMin={delayMin} />
      <Group title={r.neutral} rows={g.neutral} tone="text-info" delayMin={delayMin} />
      {settings.delay_applies ? (
        <p className={`m-0 mt-[0.25lh] ${anyStaged ? "text-warn" : "text-muted"}`} data-testid="review-delay">
          {fmt(r.delay, { mode: settings.mode, min: delayMin })}
        </p>
      ) : (
        <p className="m-0 mt-[0.25lh] text-muted">{fmt(r.noDelay, { mode: settings.mode })}</p>
      )}
      <p className="m-0 text-muted">{r.preview}</p>
      <p className="m-0 text-bright">{r.restart}</p>
      {!settings.file.comments_preserved ? (
        <p className="m-0 text-warn" data-testid="review-comments">
          <span className="tag tag-warn">[WARN]</span> {r.comments}
        </p>
      ) : null}
    </div>
  );
}

function Outcome({ result }: { result: ActionResult }) {
  const res = result.result as { backup?: string; changes?: AppliedChange[]; message?: string };
  // The daemon's own classification per row is what counts (never the client's preview).
  const rows = res.changes ?? [];
  return (
    <div className="text-muted">
      {res.backup ? <p className="m-0">{fmt(r.written, { backup: res.backup })}</p> : null}
      {rows.length > 0 ? <p className="m-0">{r.serverRows}</p> : null}
      <ul className="m-0 list-none p-0 pl-[2ch]" data-testid="server-rows">
        {rows.map((c, i) => (
          <li key={`${c.path}:${c.direction}:${i}`} className={c.applied === "staged" ? "text-warn" : ""} data-applied={c.applied}>
            <span className="text-bright">{fieldLabel(c.path, c.label)}</span> · {r.dirWord[c.direction] ?? c.direction} · {fmt(r.applied[c.applied] ?? c.applied, { due: fmtDateTime(c.due_at) })}
          </li>
        ))}
      </ul>
      <p className="m-0 text-bright">{r.restart}</p>
    </div>
  );
}

interface Args {
  profile: string;
  settings: Settings;
  patch: Patch;
  onApplied: () => void;
  onFail: (error: ApiError) => void;
}

/** `settings-apply`: typed profile name; loosening raises the dialog to "risk increasing". */
export function applySpec({ profile, settings, patch, onApplied, onFail }: Args): ActionSpec {
  const mode = asMode(settings.mode);
  const loosens = patch.rows.some((x) => x.direction === "loosens");
  const enabling = enablesAutopilot(patch.changes, patch.rows.find((x) => x.path === AUTOPILOT_ENABLED)?.old);
  return {
    kind: "settings-apply",
    profile,
    mode,
    risk: loosens ? "increase" : "neutral",
    title: r.title,
    effect: fmt(r.effect, { hash: short(settings.file.file_hash) }),
    facts: [
      ...baseFacts(profile, mode),
      { label: "perubahan", value: String(patch.changes.length) },
      ...(enabling ? [{ label: "autopilot", value: a1.settings.danger, tone: "danger" as const }] : []),
    ],
    detail: <ReviewDetail settings={settings} patch={patch} />,
    confirmLabel: r.confirm,
    run: (a) => apiU4.settingsApply(profile, settings.file.file_hash, patch.changes, a),
    invalidate: settingsInvalidate(profile),
    describe: (result) => <Outcome result={result} />,
    onDone: onApplied,
    onFail,
  };
}
