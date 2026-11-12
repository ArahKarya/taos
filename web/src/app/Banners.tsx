import { OutcomeBar } from "../actions/OutcomeBar";
import { useOverview } from "../api/queries";
import { fmt, s } from "../i18n";
import { isStale } from "../live/streamState";
import { useLive } from "../live/LiveProvider";
import { useNow } from "../ui/useNow";
import { useCurrentProfile } from "./profile";

function Line({ kind, children }: { kind: "warn" | "danger" | "info"; children: React.ReactNode }) {
  const cls = kind === "danger" ? "tag-danger" : kind === "warn" ? "tag-warn" : "bg-bg-2 text-info";
  const label = kind === "danger" ? "[KILL]" : kind === "warn" ? "[WARN]" : "[INFO]";
  return (
    <p className={`m-0 flex gap-1 px-1 ${cls}`} role={kind === "info" ? "status" : "alert"}>
      <span className="font-bold whitespace-pre">{label}</span>
      <span className="min-w-0">{children}</span>
    </p>
  );
}

/** Conditions that change how every number on screen should be read sit right under the status line. */
export function Banners() {
  const live = useLive();
  const now = useNow(1000);
  const { current, pollS } = useCurrentProfile();
  const ov = useOverview(current, pollS).data?.data;
  const stale = isStale(live, now);
  const kill = ov?.kill_switch;
  const venues = kill ? Object.entries(kill.venues) : [];

  return (
    <div aria-live="polite">
      {kill?.global ? (
        <Line kind="danger">{fmt(s.banner.killGlobal, { level: kill.global.toUpperCase(), profile: ov?.profile ?? "" })}</Line>
      ) : null}
      {!kill?.global && venues.length > 0 ? (
        <Line kind="danger">
          {fmt(s.banner.killVenue, {
            level: [...new Set(venues.map(([, l]) => l))].join("/"),
            venues: venues.map(([v]) => v).join(", "),
            profile: ov?.profile ?? "",
          })}
        </Line>
      ) : null}
      {ov && !ov.daemon.running ? <Line kind="warn">{fmt(s.banner.daemonDown, { profile: ov.profile })}</Line> : null}
      {stale ? <Line kind="warn">{fmt(s.banner.stale, { s: live.heartbeatS * 2 })}</Line> : null}
      {live.status === "polling" ? <Line kind="info">{fmt(s.banner.polling, { s: pollS })}</Line> : null}
      <OutcomeBar />
    </div>
  );
}
