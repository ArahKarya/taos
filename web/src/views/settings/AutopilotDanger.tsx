/**
 * The BERBAHAYA box of the `autopilot` settings group (A1 §5): what the LLM may decide, what it
 * can never touch, the staged enabling, and when it halts itself. Louder once the operator has
 * ticked "enabled" but not sent it yet, and repeated in the review dialog.
 */
import type { Mode } from "../../api/types";
import { fmt } from "../../i18n";
import { a1 } from "../../i18n/a1";

const t = a1.settings;

export function AutopilotDanger({ enabling }: { enabling: boolean }) {
  return (
    <div role={enabling ? "alert" : "note"} className="autopilot-danger" data-testid="autopilot-danger" data-enabling={enabling ? "true" : undefined}>
      <p className="m-0 font-bold">
        <span className="tag tag-danger">[{t.danger}]</span> {t.title}
      </p>
      <ul>
        {t.lines.map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
      {enabling ? (
        <p className="m-0 mt-[0.25lh] font-bold text-loss" data-testid="autopilot-enabling">
          {t.enabling}
        </p>
      ) : null}
    </div>
  );
}

/** Review dialog block when the patch turns the autopilot on. */
export function AutopilotReviewWarning({ mode }: { mode: Mode | null }) {
  const live = mode === "live" || mode === "live_micro";
  return (
    <div className="autopilot-danger" data-testid="review-autopilot" role="note">
      <p className="m-0 font-bold">
        <span className="tag tag-danger">[{t.danger}]</span> {t.reviewTitle}
      </p>
      <p className="m-0">{fmt(t.reviewBody, { live: live ? t.reviewLive : "" })}</p>
    </div>
  );
}
