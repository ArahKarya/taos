import { memo, useMemo, useState } from "react";
import type { ActivityEvent } from "../../api/typesMonitor";
import { fmt } from "../../i18n";
import { mon } from "../../i18n/monitor";
import { describe, feedRows, FILTERS, matches, type FeedRow, type Filter } from "../../lib/monitor";
import { fmtClock } from "../../lib/time";
import { Empty } from "../../ui/States";
import { Pane } from "../../ui/Pane";
import { KindLabel, TONE_CLASS } from "./bits";

/** "16:30:07.2" in WIB (tenths: several events land in the same second). */
function stamp(iso: string): string {
  const tenth = Math.floor((Date.parse(iso) % 1000) / 100);
  return `${fmtClock(iso)}.${Number.isFinite(tenth) ? tenth : 0}`;
}

function Row({ row }: { row: FeedRow }) {
  const e = row.event;
  const d = describe(e, row.start);
  return (
    <li className="mon-row" data-testid="feed-row" data-kind={e.kind}>
      <span className="text-muted">{stamp(e.at)}</span>
      <KindLabel kind={e.kind} />
      <span className="mon-text">
        {d.text}
        {d.status ? (
          <>
            {" · "}
            <span className={TONE_CLASS[d.tone]}>{d.status}</span>
          </>
        ) : null}
      </span>
    </li>
  );
}

interface FeedProps {
  events: readonly ActivityEvent[];
  held: number;
  paused: boolean;
  onPause: () => void;
  onResume: () => void;
}

/** Memoised: the view re-renders twice a second for the timers; the feed only on new events. */
export const FeedPane = memo(function FeedPane({ events, held, paused, onPause, onResume }: FeedProps) {
  const [filter, setFilter] = useState<Filter>("all");
  const shown = useMemo(() => feedRows(events).filter((r) => matches(r.event, filter)), [events, filter]);
  return (
    <Pane title={mon.feed} id="mon-feed" className="mon-s4" aside={<span>{mon.feedAside}</span>}>
      <div className="mon-toolbar">
        <div role="group" aria-label={mon.filters} className="flex flex-wrap gap-1">
          {FILTERS.map((f) => (
            <button key={f} type="button" className={`btn mon-chip ${f === "all" ? "" : `mon-k-${f}`}`} aria-pressed={filter === f} onClick={() => setFilter(f)}>
              {(mon.filter[f] ?? f).toUpperCase()}
            </button>
          ))}
        </div>
        <button type="button" className={`btn ${paused ? "btn-pri" : ""}`} aria-pressed={paused} onClick={paused ? onResume : onPause} data-testid="feed-pause">
          <span aria-hidden="true">{paused ? "▶" : "⏸"}</span> {paused ? mon.resume.toUpperCase() : mon.pause.toUpperCase()}
          {paused && held > 0 ? <span>({fmt(mon.held, { n: held })})</span> : null}
        </button>
      </div>
      {events.length === 0 ? <Empty>{mon.feedEmpty}</Empty> : null}
      {events.length > 0 && shown.length === 0 ? <Empty>{mon.feedFiltered}</Empty> : null}
      {shown.length > 0 ? (
        <ol className="mon-feed m-0 list-none p-0" aria-label={mon.feed}>
          {shown.map((r) => (
            <Row key={r.event.seq} row={r} />
          ))}
        </ol>
      ) : null}
    </Pane>
  );
});
