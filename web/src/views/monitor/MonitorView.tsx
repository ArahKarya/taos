import { ApiError } from "../../api/client";
import { useCurrentProfile } from "../../app/profile";
import { fmt } from "../../i18n";
import { mon } from "../../i18n/monitor";
import { latestCycle, perMinute } from "../../lib/monitor";
import { ErrorState, NotAvailable, Skeleton } from "../../ui/States";
import { useNow } from "../../ui/useNow";
import { ViewTitle } from "../../ui/ViewTitle";
import { CyclePane } from "./CyclePane";
import { FeedPane } from "./FeedPane";
import { RunningPane } from "./RunningPane";
import { SchedulePane } from "./SchedulePane";
import { POLL_MS, useMonitor, type Transport } from "./useMonitor";

function LiveBadge({ transport, rate }: { transport: Transport; rate: number }) {
  const label = transport === "stream" ? mon.live : transport === "polling" ? mon.polling : mon.connecting;
  return (
    <span className="mon-live" data-transport={transport} data-testid="monitor-live">
      <span aria-hidden="true" className="mon-dot" />
      <span className="font-bold">{label}</span>
      <span className="text-muted">
        {" · "}
        {fmt(mon.transport[transport] ?? transport, { s: POLL_MS / 1000 })} · {fmt(mon.rate, { n: rate })}
      </span>
    </span>
  );
}

function Monitor({ profile }: { profile: string }) {
  const { state, transport, error, pause, resume } = useMonitor(profile);
  const now = useNow(500);
  const daemon = state.daemon;
  const all = [...state.events, ...state.held];
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <ViewTitle title={mon.title} crumbs={[profile]} aside={<LiveBadge transport={transport} rate={perMinute(all, now)} />} />
      {!state.loaded && !error ? <Skeleton lines={6} /> : null}
      {error && !(error instanceof ApiError && error.code === "bad_cursor") ? <ErrorState error={error} /> : null}
      {daemon && !daemon.available ? <NotAvailable>{mon.daemon[daemon.code ?? ""] ?? daemon.code}</NotAvailable> : null}
      {state.gap ? <p className="m-0 text-warn">{mon.gap}</p> : null}
      {state.loaded ? (
        <div className="mon-grid">
          <RunningPane running={state.running} events={all} now={now} />
          <CyclePane cycle={latestCycle(all, state.running)} now={now} />
          <SchedulePane rows={state.schedule} now={now} />
          <FeedPane events={state.events} held={state.held.length} paused={state.paused} onPause={pause} onResume={resume} />
        </div>
      ) : null}
      <p className="m-0 text-muted" data-testid="monitor-privacy">
        {mon.privacy}
      </p>
    </div>
  );
}

/** Monitor Live: what the daemon is doing now (running work, autopilot cycle, schedule, feed). */
export default function MonitorView() {
  const { current } = useCurrentProfile();
  if (!current) return <ViewTitle title={mon.title} />;
  // A new key per profile: the feed, cursor and pause state never leak between profiles.
  return <Monitor key={current} profile={current} />;
}
