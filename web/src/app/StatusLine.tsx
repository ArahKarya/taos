import { useOverview, useSession } from "../api/queries";
import { s } from "../i18n";
import { feedHealth, killText, serverAlerts } from "../lib/health";
import { fmtClock } from "../lib/time";
import { useLive } from "../live/LiveProvider";
import { ModeBadge } from "../ui/ModeBadge";
import { useNow } from "../ui/useNow";
import { useCurrentProfile } from "./profile";

function Clock() {
  const now = useNow(1000);
  return (
    <span className="seg text-muted" aria-label="waktu WIB">
      {fmtClock(new Date(now).toISOString())} {s.status.wib}
    </span>
  );
}

function StreamSeg() {
  const live = useLive();
  const isLive = live.status === "live";
  return (
    <span className="seg whitespace-nowrap" title={s.status.streamLabel[live.status]} aria-label={s.status.streamLabel[live.status]}>
      <span className={isLive ? "text-profit" : live.status === "polling" ? "text-warn" : "text-loss"} aria-hidden="true">
        {isLive ? "●" : "◌"}
      </span>{" "}
      <span className={isLive ? "text-bright" : "text-muted"}>{s.status.stream[live.status]}</span>
      {isLive ? <span className="cursor-block ml-1" aria-hidden="true" /> : null}
    </span>
  );
}

/** How this browser is authenticated, kept quiet: `auth tailnet 100.64.0.7`. */
function AuthSeg() {
  const session = useSession().data?.data;
  if (!session) return null;
  const mode = session.auth;
  const tlsBad = serverAlerts(session).length > 0;
  return (
    <>
      {tlsBad ? (
        <span className="seg whitespace-nowrap">
          <span className="tag tag-warn">[TLS]</span>
        </span>
      ) : null}
      <span className="seg whitespace-nowrap text-muted max-lg:hidden" title={`${s.auth.label}: ${mode} · ${session.peer}`}>
        {s.auth.label} {s.auth[mode]} {session.peer}
      </span>
    </>
  );
}

export function StatusLine({ onSwitchProfile }: { onSwitchProfile: () => void }) {
  const { current, pollS } = useCurrentProfile();
  const ov = useOverview(current, pollS).data?.data;
  const mode = ov?.mode;
  const kill = ov?.kill_switch;
  const feed = ov ? feedHealth(ov.market_data) : null;

  return (
    <header className="statusline" data-mode={mode === "live" ? "live" : undefined}>
      <div className="flex flex-wrap items-center gap-y-0 px-1 leading-[1.6]">
        <span className="seg font-bold text-pri">TAOS</span>
        <span className="seg flex items-center gap-1">
          <button
            type="button"
            className="focus-inset cursor-pointer border-0 bg-transparent p-0 font-[inherit] text-bright"
            onClick={onSwitchProfile}
            aria-label={`${s.status.switchProfile}: ${current ?? s.status.noProfile}`}
          >
            {current ?? s.status.noProfile} <span className="text-muted" aria-hidden="true">▾</span>
          </button>
          <ModeBadge mode={mode} />
        </span>
        <span className="seg whitespace-nowrap">
          <span className="text-muted">{s.status.kill} </span>
          {kill?.active ? (
            <span className="tag tag-danger">[{killText(kill).toUpperCase()}]</span>
          ) : (
            <span className={kill ? "text-fg" : "text-muted"}>{kill ? s.status.killOff : "-"}</span>
          )}
        </span>
        <span className="seg whitespace-nowrap">
          <span className="text-muted">{s.status.daemon} </span>
          {ov ? (
            ov.daemon.running ? (
              <span className="text-profit">● {s.status.up}</span>
            ) : (
              <span className="tag tag-fail">[{s.status.down.toUpperCase()}]</span>
            )
          ) : (
            "-"
          )}
        </span>
        <span className="seg whitespace-nowrap max-sm:hidden">
          <span className="text-muted">{s.status.feed} </span>
          {feed ? <span className={feed.tag === "ok" ? "text-fg" : feed.tag === "off" ? "text-muted" : "text-warn"}>{feed.text}</span> : "-"}
        </span>
        <StreamSeg />
        <AuthSeg />
        <span className="ml-auto max-md:hidden">
          <Clock />
        </span>
      </div>
    </header>
  );
}
