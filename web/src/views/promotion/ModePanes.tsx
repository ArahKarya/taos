import { Link } from "react-router";
import { useActions } from "../../actions/ActionsProvider";
import type { Actor } from "../../actions/actor";
import type { Mode } from "../../api/types";
import type { Promotion } from "../../api/typesU5";
import { fmt } from "../../i18n";
import { cannotActText } from "../../i18n/u3";
import { u5 } from "../../i18n/u5";
import { blockers, durationText, isLiveMode } from "../../lib/promotion";
import { checkLabel } from "../../i18n/u5";
import { ModeBadge } from "../../ui/ModeBadge";
import { Pane } from "../../ui/Pane";
import { Empty } from "../../ui/States";
import { Tag } from "../../ui/Tag";
import { Checklist } from "./Checklist";
import { demoteSpec, promoteSpec, type PromoteOptions } from "./specs";
import { promotionWarningText } from "../../i18n/q1";

const asMode = (m: string | null | undefined) => (m ?? null) as Mode | null;

/** Inverse band for live / live_micro: the words carry it, not only the colour. */
export function LiveBand({ mode, testId }: { mode: string | null | undefined; testId?: string }) {
  if (!isLiveMode(mode)) return null;
  return (
    <p className={`promo-band m-0 ${mode === "live" ? "tag-danger" : "tag-warn"}`} role="note" data-testid={testId}>
      [{String(mode).toUpperCase()}] {u5.mode.realMoney} · {fmt(u5.mode.liveNote, { mode: String(mode) })}
    </p>
  );
}

export function RestartNotice({ p }: { p: Promotion }) {
  if (!p.restart_required) return null;
  return (
    <div className="promo-restart" role="alert" data-testid="restart-notice">
      <p className="m-0 font-bold">[!] {u5.mode.restartTitle}</p>
      <p className="m-0">{fmt(u5.mode.restart, { current: p.current_mode ?? "?", running: p.running_mode ?? "?" })}</p>
      <Link to={`/pengaturan/${encodeURIComponent(p.profile)}#restart`} className="font-bold underline">
        {u5.mode.restartLink}
      </Link>
    </div>
  );
}

export function ModePane({ p }: { p: Promotion }) {
  return (
    <Pane title={u5.pane.mode} id="promo-mode">
      <dl className="kv m-0 [&_dd]:text-left">
        <dt>{u5.mode.current}</dt>
        <dd data-testid="current-mode">
          <ModeBadge mode={asMode(p.current_mode)} />
        </dd>
        <dt>{u5.mode.running}</dt>
        <dd data-testid="running-mode">{p.running_mode ? <ModeBadge mode={asMode(p.running_mode)} /> : <span className="text-muted">{u5.mode.unknown}</span>}</dd>
      </dl>
      <LiveBand mode={p.current_mode} testId="current-live-band" />
    </Pane>
  );
}

interface NextProps {
  p: Promotion;
  actor: Actor;
  options: PromoteOptions;
}

function NextHead({ p }: { p: Promotion }) {
  const next = p.next;
  if (!next) return <Empty>{u5.next.none}</Empty>;
  return (
    <>
      <p className="m-0 flex flex-wrap items-center gap-x-1">
        <span className="text-muted">{u5.next.target}</span> <ModeBadge mode={asMode(p.current_mode)} /> → <ModeBadge mode={asMode(next.mode)} />
        <Tag kind={next.ready ? "ok" : "fail"} label={next.ready ? u5.next.ready.slice(0, 4) : "FAIL"} />
        <span className={next.ready ? "font-bold text-profit" : "font-bold text-loss"} data-testid="next-ready">
          {next.ready ? u5.next.ready : u5.next.notReady}
        </span>
      </p>
      <p className="m-0">
        <span className="text-muted">{u5.next.where}: </span>
        {next.applies_here ? <span className="text-bright">{u5.next.here}</span> : <span className="font-bold text-warn">{u5.next.newProfile}</span>}
      </p>
      {!next.applies_here ? <p className="m-0 text-warn">{u5.next.newProfileNote}</p> : null}
      {next.delayed ? <p className="m-0 text-muted">{fmt(u5.next.delay, { cool: durationText(next.delay_s), window: durationText(next.commit_window_s) })}</p> : null}
      <LiveBand mode={next.mode} testId="next-live-band" />
    </>
  );
}

export function NextPane({ p, actor, options }: NextProps) {
  const actions = useActions();
  const next = p.next;
  const blocked = next ? blockers(p.checklist, next.blocked_by) : [];
  const canPromote = !!next && next.applies_here && next.ready && blocked.length === 0 && !p.stage && actor.canAct;
  const why = !actor.canAct ? cannotActText(actor.reasonCode) : next && blocked.length > 0 ? fmt(u5.next.blocked, { items: blocked.map((id) => checkLabel(id, id)).join(", ") }) : "";
  return (
    <Pane title={u5.pane.next} id="promo-next" className={isLiveMode(next?.mode) ? "promo-live-pane" : ""}>
      <NextHead p={p} />
      {next ? (
        <>
          <h3 className="m-0 mt-[0.25lh] text-[1em] font-normal text-muted">── {u5.pane.checklist}</h3>
          <Checklist items={p.checklist} blockedBy={next.blocked_by} />
          {next.applies_here ? (
            <div className="mt-[0.25lh] flex flex-wrap items-center gap-x-2 gap-y-[0.25lh]">
              <button type="button" className="btn btn-warn" disabled={!canPromote} onClick={() => actions.open(promoteSpec(p, next.mode, options))}>
                {fmt(u5.next.promote, { mode: next.mode })}
              </button>
              <span className="text-muted">{why}</span>
            </div>
          ) : null}
        </>
      ) : null}
      {p.guidance ? (
        <>
          <h3 className="m-0 mt-[0.25lh] text-[1em] font-normal text-muted">── {u5.next.guidance}</h3>
          <p className="m-0 [overflow-wrap:anywhere]">{p.guidance}</p>
          <p className="m-0 text-muted">
            <code>{fmt(u5.next.cliHint, { profile: p.profile })}</code>
          </p>
        </>
      ) : null}
    </Pane>
  );
}

export function DemotePane({ p, actor, openPositions }: { p: Promotion; actor: Actor; openPositions: number | null }) {
  const actions = useActions();
  return (
    <Pane title={u5.pane.demote} id="promo-demote">
      {p.demote.length === 0 ? (
        <Empty>{u5.demote.none}</Empty>
      ) : (
        <div className="flex flex-wrap items-center gap-x-2 gap-y-[0.25lh]">
          {p.demote.map((m) => (
            <button key={m} type="button" className="btn btn-outline-danger" disabled={!actor.canAct} onClick={() => actions.open(demoteSpec(p, m, openPositions))}>
              {fmt(u5.demote.button, { mode: m })}
            </button>
          ))}
        </div>
      )}
      <p className="m-0 mt-[0.25lh] text-muted">{u5.demote.note}</p>
    </Pane>
  );
}

export function WarningsPane({ warnings }: { warnings: readonly string[] }) {
  if (warnings.length === 0) return null;
  return (
    <Pane title={u5.pane.warnings} id="promo-warnings" aside={<span>{warnings.length}</span>}>
      <ul className="m-0 list-none p-0">
        {warnings.map((w) => (
          <li key={w} className="[overflow-wrap:anywhere]">
            <span className="tag tag-warn">[WARN]</span> {promotionWarningText(w)}
          </li>
        ))}
      </ul>
    </Pane>
  );
}
