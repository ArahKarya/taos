import { Link } from "react-router";
import { useActions } from "../../actions/ActionsProvider";
import { Identity } from "../../actions/Identity";
import { useActor } from "../../actions/actor";
import type { ApiError } from "../../api/client";
import type { Settings } from "../../api/typesU4";
import { fmt } from "../../i18n";
import { sectionTitle, u4 } from "../../i18n/u4settings";
import { MAX_CHANGES, type Draft, type DraftValue, type Patch } from "../../lib/settings";
import { Pane } from "../../ui/Pane";
import { a1 } from "../../i18n/a1";
import { AUTOPILOT_ENABLED, AUTOPILOT_SECTION } from "../../lib/autopilot";
import { AutopilotDanger } from "./AutopilotDanger";
import { FieldRow } from "./FieldRow";
import { applySpec } from "./reviewSpec";

interface SectionsProps {
  settings: Settings;
  draft: Draft;
  disabled: boolean;
  onChange: (path: string, value: DraftValue) => void;
  onReset: (path: string) => void;
}

/** The draft (or file) value of `autopilot.enabled` is on while the file says off. */
function enablingAutopilot(settings: Settings, draft: Draft): boolean {
  const field = settings.sections.find((x) => x.key === AUTOPILOT_SECTION)?.fields.find((f) => f.path === AUTOPILOT_ENABLED);
  return !!field && field.value !== true && draft[AUTOPILOT_ENABLED] === true;
}

export function Sections({ settings, draft, disabled, onChange, onReset }: SectionsProps) {
  return (
    <>
      {settings.sections.map((section) => (
        <Pane
          key={section.key}
          title={sectionTitle(section.key, section.title)}
          id={`section-${section.key}`}
          aside={
            section.key === AUTOPILOT_SECTION ? (
              <span className="flex gap-x-1">
                <span className="tag tag-danger">[{a1.settings.danger}]</span>
                <span>{section.fields.length}</span>
              </span>
            ) : (
              <span>{section.fields.length}</span>
            )
          }
        >
          {section.key === AUTOPILOT_SECTION ? <AutopilotDanger enabling={enablingAutopilot(settings, draft)} /> : null}
          <ul className="m-0 list-none p-0">
            {section.fields.map((field) => (
              <FieldRow key={field.path} field={field} draft={draft[field.path]} delayApplies={settings.delay_applies} disabled={disabled} onChange={onChange} onReset={onReset} />
            ))}
          </ul>
        </Pane>
      ))}
    </>
  );
}

interface BarProps {
  profile: string;
  settings: Settings;
  patch: Patch;
  onDiscard: () => void;
  onApplied: () => void;
  onFail: (error: ApiError) => void;
}

/** Sticky summary of pending edits with the one way to send them: the review dialog. */
export function ReviewBar({ profile, settings, patch, onDiscard, onApplied, onFail }: BarProps) {
  const actions = useActions();
  const actor = useActor(profile);
  const nInvalid = Object.keys(patch.invalid).length;
  const n = patch.changes.length;
  if (n === 0 && nInvalid === 0) return null;
  const block = !actor.canAct ? null : !settings.file.valid ? u4.edits.blockedFile : nInvalid > 0 ? u4.edits.blockedInvalid : n > MAX_CHANGES ? u4.edits.blockedMany : n === 0 ? u4.edits.none : null;
  const review = () => actions.open(applySpec({ profile, settings, patch, onApplied, onFail }));
  return (
    <div className="review-bar" role="region" aria-label={u4.edits.review} data-testid="review-bar">
      <span className="font-bold text-bright">{fmt(u4.edits.bar, { n })}</span>
      {nInvalid > 0 ? <span className="text-loss">{fmt(u4.edits.invalid, { n: nInvalid })}</span> : null}
      {block ? <span className="text-muted">{block}</span> : null}
      <span className="ml-auto flex flex-wrap gap-x-1 gap-y-[0.25lh]">
        <button type="button" className="btn" onClick={onDiscard}>
          {u4.edits.discard}
        </button>
        <button type="button" className="btn btn-pri" disabled={!actor.canAct || block !== null} onClick={review}>
          {u4.edits.review}…
        </button>
      </span>
      {!actor.canAct ? <Identity actor={actor} className="basis-full" /> : null}
    </div>
  );
}

export function StaleBanner({ onReload, reloading }: { onReload: () => void; reloading: boolean }) {
  return (
    <div role="alert" className="stale-banner" data-testid="stale-banner">
      <p className="m-0 font-bold text-warn">
        <span className="tag tag-warn">[WARN]</span> {u4.stale.title}
      </p>
      <p className="m-0">{u4.stale.body}</p>
      <button type="button" className="btn btn-pri mt-[0.25lh]" onClick={onReload} disabled={reloading}>
        {u4.stale.reload}
      </button>
    </div>
  );
}

export function CliPane({ profile, settings }: { profile: string; settings: Settings }) {
  return (
    <Pane title={u4.cli.pane} id="cli-only" aside={<span className="tag tag-skip">[ CLI ]</span>}>
      <p className="m-0 text-muted">{u4.cli.note}</p>
      <p className="m-0 text-bright [overflow-wrap:anywhere]">$ {fmt(u4.cli.cmd, { profile })}</p>
      <ul className="m-0 mt-[0.25lh] flex list-none flex-wrap gap-x-2 p-0">
        {settings.cli_only.map((c) => (
          <li key={c} className="text-fg">
            <span className="text-muted" aria-hidden="true">
              ·{" "}
            </span>
            {c}
          </li>
        ))}
      </ul>
      <p className="m-0 mt-[0.25lh] text-muted">
        {u4.cli.mode}{" "}
        <Link to={`/sistem/${encodeURIComponent(profile)}/promosi`} className="text-pri">
          {u4.cli.promotion} →
        </Link>
      </p>
    </Pane>
  );
}
