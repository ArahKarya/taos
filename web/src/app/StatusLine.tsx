import { useNavigate } from "react-router";
import { useActions } from "../actions/ActionsProvider";
import { useOverview, useProfiles, useSession } from "../api/queries";
import type { KillSwitch } from "../api/types";
import { s } from "../i18n";
import { term } from "../i18n/term";
import { killText, serverAlerts } from "../lib/health";
import { fmtClock } from "../lib/time";
import { useLive } from "../live/LiveProvider";
import { useNow } from "../ui/useNow";
import { CommandBar } from "./CommandBar";
import { useCurrentProfile } from "./profile";
import { Ticker } from "./Ticker";

const MONTHS = ["JAN", "FEB", "MAR", "APR", "MEI", "JUN", "JUL", "AGU", "SEP", "OKT", "NOV", "DES"];
const WIB_OFFSET_MS = 7 * 60 * 60 * 1000;

/** "14 NOV 2026" in WIB (the day can differ from the browser's local day). */
export function wibDate(ms: number): string {
  const w = new Date(ms + WIB_OFFSET_MS);
  return `${String(w.getUTCDate()).padStart(2, "0")} ${MONTHS[w.getUTCMonth()] ?? ""} ${w.getUTCFullYear()}`;
}

function Clock() {
  const now = useNow(1000);
  return (
    <span className="whitespace-nowrap text-muted" aria-label="waktu WIB">
      <span className="max-sm:hidden">{wibDate(now)} </span>
      <span className="font-bold text-pri">
        {fmtClock(new Date(now).toISOString())} {s.status.wib}
      </span>
    </span>
  );
}

function StreamSeg() {
  const live = useLive();
  const isLive = live.status === "live";
  return (
    <span className="whitespace-nowrap" title={s.status.streamLabel[live.status]} aria-label={s.status.streamLabel[live.status]}>
      <span className={isLive ? "text-profit" : live.status === "polling" ? "text-warn" : "text-loss"} aria-hidden="true">
        {isLive ? "●" : "◌"}
      </span>{" "}
      <span className={isLive ? "text-bright" : "text-muted"}>{s.status.stream[live.status]}</span>
    </span>
  );
}

/** How this browser is authenticated, kept quiet: `auth tailnet 100.64.0.7` (footer). */
export function AuthSeg() {
  const session = useSession().data?.data;
  if (!session) return null;
  const mode = session.auth;
  const tlsBad = serverAlerts(session).length > 0;
  return (
    <span className="whitespace-nowrap text-muted" title={`${s.auth.label}: ${mode} · ${session.peer}`}>
      {tlsBad ? <span className="tag tag-warn">[TLS]</span> : null} {s.auth.label} {s.auth[mode]} {session.peer}
    </span>
  );
}

/**
 * The kill switch is one tap away from every screen: off = opens the kill confirmation (same as
 * Shift+K); on = goes to Risiko, where resume lives (risk-increasing, never from the status bar).
 */
function KillSeg({ profile, kill }: { profile: string | null; kill: KillSwitch | undefined }) {
  const actions = useActions();
  const navigate = useNavigate();
  const cls = "focus-inset cursor-pointer border-0 bg-transparent p-0 font-[inherit] whitespace-nowrap";
  if (!kill || !profile) {
    return (
      <span className="whitespace-nowrap">
        <span className="text-muted">{s.status.kill} </span>
        <span className="text-muted">-</span>
      </span>
    );
  }
  if (kill.active) {
    return (
      <button type="button" className={cls} onClick={() => navigate(`/risiko/${encodeURIComponent(profile)}`)} aria-label={s.status.killActive} data-testid="kill-seg">
        <span className="text-muted">{s.status.kill} </span>
        <span className="tag tag-danger">[{killText(kill).toUpperCase()}]</span>
      </button>
    );
  }
  return (
    <button type="button" className={`${cls} kill-seg`} onClick={() => actions.kill(profile)} aria-label={s.status.killButton} title={s.status.killButton} data-testid="kill-seg">
      <span className="text-muted">{s.status.kill} </span>
      <span className="font-bold text-profit underline decoration-dotted underline-offset-2">{s.status.killOff.toUpperCase()}</span>
      <span className="keycap ml-1 max-md:hidden" aria-hidden="true">
        K
      </span>
    </button>
  );
}

function Brand() {
  return (
    <span className="flex items-center gap-1 whitespace-nowrap">
      <span className="term-logo" aria-hidden="true">
        T
      </span>
      <span className="font-bold tracking-[0.15em] text-pri">TAOS</span>
      <span className="text-muted max-sm:hidden">{term.brand}</span>
    </span>
  );
}

/** One tab per profile (`NAME · MODE`); the current one is pressed. Same switch as `p` / the palette. */
function ProfileTabs() {
  const { current, all, select } = useCurrentProfile();
  const modes = new Map((useProfiles().data?.data ?? []).map((p) => [p.name, p.mode]));
  if (all.length === 0) return <span className="text-muted">{s.status.noProfile}</span>;
  return (
    <div role="group" aria-label={term.profiles} className="flex min-w-0 flex-wrap gap-1">
      {all.map((p) => {
        const on = p === current;
        const mode = modes.get(p);
        return (
          <button key={p} type="button" aria-pressed={on} onClick={() => select(p)} className={`term-tab ${on ? "term-tab-on" : ""}`}>
            {p.toUpperCase()}
            {mode ? ` · ${mode.toUpperCase()}` : ""}
          </button>
        );
      })}
    </div>
  );
}

/** Header: logo, command bar, profile tabs, stream state and the WIB clock; the ticker under it. */
export function StatusLine() {
  const { current, pollS } = useCurrentProfile();
  const ov = useOverview(current, pollS).data?.data;
  return (
    <header className="statusline" data-mode={ov?.mode === "live" ? "live" : undefined}>
      <div className="term-top">
        <Brand />
        <CommandBar />
        <ProfileTabs />
        <span className="flex items-center gap-2 whitespace-nowrap">
          <StreamSeg />
          <Clock />
        </span>
      </div>
      <Ticker ov={ov} kill={<KillSeg profile={current} kill={ov?.kill_switch} />} />
    </header>
  );
}
