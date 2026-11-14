/**
 * Panel 5: the autopilot in brief. The two buttons are the Strategi panel's own buttons
 * (`RunNowButton`, `OffButton`): same typed confirmation dialog, same action path, no new one.
 */
import { Link } from "react-router";
import { ApiError } from "../../api/client";
import { useAutopilot } from "../../api/queriesA1";
import type { AutopilotDecision } from "../../api/typesA1";
import type { PanelDef } from "../../app/terminal";
import { a1, actionWord, stateText, verdictWord } from "../../i18n/a1";
import { term } from "../../i18n/term";
import { isSystemRow, reasonText, verdictTag } from "../../lib/autopilot";
import { fmtClock } from "../../lib/time";
import { ErrorState, NotAvailable, Skeleton } from "../../ui/States";
import { Tag } from "../../ui/Tag";
import { OffButton, RunNowButton, StateChip } from "../strategies/AutopilotPane";
import { TermPanel } from "./TermPanel";

const RECENT = 3;

function Recent({ items }: { items: readonly AutopilotDecision[] }) {
  if (items.length === 0) return <p className="m-0 text-muted">{a1.decisionsEmpty}</p>;
  return (
    <ol className="m-0 list-none p-0" aria-label={term.autopilot.recent}>
      {items.slice(0, RECENT).map((d) => (
        <li key={d.id} className="flex min-w-0 flex-wrap gap-x-1" data-testid="ap-recent">
          <time dateTime={d.at} className="text-muted">
            {fmtClock(d.at).slice(0, 5)}
          </time>
          <span className={isSystemRow(d) ? "italic text-muted" : "text-bright"}>{actionWord(d.action)}</span>
          {d.strategy ? <span>{d.strategy}</span> : null}
          <Tag kind={isSystemRow(d) ? "skip" : verdictTag(d.verdict)} label={verdictWord(d.verdict)} />
          <span className="min-w-0 basis-full truncate text-muted">{reasonText(d)}</span>
        </li>
      ))}
    </ol>
  );
}

export function AutopilotPanel({ panel, profile }: { panel: PanelDef; profile: string }) {
  const q = useAutopilot(profile);
  const na = q.error instanceof ApiError && (q.error.status === 404 || q.error.status === 503);
  const ap = q.data?.data;
  return (
    <TermPanel panel={panel}>
      {q.isPending ? <Skeleton lines={3} /> : null}
      {na ? <NotAvailable>{a1.na}</NotAvailable> : null}
      {q.error && !na && !ap ? (
        <>
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
          <OffButton profile={profile} ap={null} />
        </>
      ) : null}
      {ap ? (
        <>
          <div className="flex flex-wrap items-baseline gap-x-1">
            <StateChip state={ap.state} testId="ap-panel-state" />
            {/* The long state sentence only when it matters (halted); the full text lives on Strategi. */}
            {ap.state === "halted" ? <span className="text-loss">{stateText(ap.state)}</span> : null}
            {ap.dev_mode ? <span className="text-fg">{term.autopilot.dev}</span> : null}
          </div>
          {ap.state === "on" && ap.next_cycle_at ? (
            <div>
              <span className="text-muted">{term.autopilot.next}</span> <span className="text-bright">{fmtClock(ap.next_cycle_at).slice(0, 5)} WIB</span>
            </div>
          ) : null}
          {ap.reason ? <p className={`m-0 [overflow-wrap:anywhere] ${ap.state === "halted" ? "font-bold text-loss" : "text-muted"}`}>{ap.reason}</p> : null}
          <Recent items={ap.decisions} />
          <div className="flex flex-wrap items-start gap-x-2 gap-y-[0.25lh]">
            <RunNowButton profile={profile} ap={ap} />
            <OffButton profile={profile} ap={ap} />
          </div>
          <Link to={`/strategi/${encodeURIComponent(profile)}`} className="text-pri">
            {term.autopilot.more} →
          </Link>
        </>
      ) : null}
    </TermPanel>
  );
}
