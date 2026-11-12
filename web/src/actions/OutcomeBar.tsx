import { Link } from "react-router";
import { u3 } from "../i18n/u3";
import { fmtClock } from "../lib/time";
import { auditHref } from "./ActionDialog";
import { useActions } from "./ActionsProvider";

/** The last action's outcome stays under the status line until dismissed (also after Esc). */
export function OutcomeBar() {
  const { outcome, dismiss } = useActions();
  if (!outcome) return null;
  return (
    <p className="m-0 flex flex-wrap items-baseline gap-x-1 bg-bg-2 px-1" role="status" data-testid="outcome-bar">
      <span className={`tag ${outcome.ok ? "tag-ok" : "tag-fail"}`}>{outcome.ok ? "[ OK ]" : "[FAIL]"}</span>
      <span className="text-muted">{fmtClock(new Date(outcome.at).toISOString())}</span>
      <span className="text-muted">{outcome.profile} ·</span>
      <span className="min-w-0 text-bright">
        {outcome.title}: {outcome.text}
      </span>
      {outcome.auditId ? (
        <Link to={auditHref(outcome.profile, outcome.auditId)} className="text-pri">
          {u3.dialog.audit} →
        </Link>
      ) : null}
      <button type="button" className="ml-auto cursor-pointer border-0 bg-transparent px-1 font-[inherit] text-muted hover:text-bright" onClick={dismiss} aria-label={u3.dialog.close}>
        ×
      </button>
    </p>
  );
}
