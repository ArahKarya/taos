/**
 * A1 autopilot panel on Strategi: state chip, since / next cycle, today's quota, the decision
 * log (newest first, rows open in place), and two actions: switch it off (typed) and run one
 * cycle now (typed; only moves the scheduler's next cycle, every cycle guard still applies, and it
 * is disabled with the server's reason unless the autopilot is on and idle). There is deliberately
 * no "turn on" here: turning on is a loosening and goes through Pengaturan (staged 30 minutes on a
 * running profile).
 */
import { Link } from "react-router";
import { useActions } from "../../actions/ActionsProvider";
import { Identity } from "../../actions/Identity";
import { useActor } from "../../actions/actor";
import type { ActionSpec } from "../../actions/spec";
import { ApiError } from "../../api/client";
import { apiA1 } from "../../api/endpointsA1";
import { useOverview } from "../../api/queries";
import { qkA1, useAutopilot } from "../../api/queriesA1";
import type { Mode } from "../../api/types";
import type { Autopilot, AutopilotDecision } from "../../api/typesA1";
import { useCurrentProfile } from "../../app/profile";
import { fmt } from "../../i18n";
import { a1, actionWord, quotaText, runNowBlock, stateText, stateWord, verdictWord } from "../../i18n/a1";
import { u3 } from "../../i18n/u3";
import { canTurnOff, decisionKey, isSystemRow, paramLines, reasonText, stateChip, verdictTag } from "../../lib/autopilot";
import { fmtDateTime } from "../../lib/time";
import { ExpandList } from "../../ui/ExpandList";
import { Meter } from "../../ui/Meter";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, NotAvailable, Skeleton } from "../../ui/States";
import { Tag } from "../../ui/Tag";

export function StateChip({ state, testId = "autopilot-state" }: { state: string; testId?: string }) {
  return (
    <span className={stateChip(state).cls} data-testid={testId} data-state={state}>
      [{stateWord(state).padStart(4, " ").padEnd(6, " ")}]
    </span>
  );
}

/** `ap` null = the read failed: switching off still works (it never depends on the read). */
export function offSpec(profile: string, mode: Mode | null, ap: Autopilot | null): ActionSpec {
  return {
    kind: "autopilot-off",
    profile,
    mode,
    title: a1.off.title,
    effect: a1.off.effect,
    facts: [
      { label: u3.dialog.profile, value: profile },
      { label: u3.dialog.mode, value: (mode ?? "?").toUpperCase(), tone: mode === "live" ? "danger" : mode === "live_micro" ? "warn" : undefined },
      { label: a1.off.stateFact, value: ap ? stateWord(ap.state) : a1.off.stateUnknown, tone: "warn" },
    ],
    confirmLabel: a1.off.confirm,
    run: (a) => apiA1.off(profile, a),
    invalidate: [qkA1.autopilot(profile), ["u2", "audit", profile]],
  };
}

/** Only offered from a successful read: the button needs the server's `run_now` verdict. */
export function runNowSpec(profile: string, mode: Mode | null, ap: Autopilot): ActionSpec {
  return {
    kind: "autopilot-run-now",
    profile,
    mode,
    title: a1.runNow.title,
    effect: a1.runNow.effect,
    facts: [
      { label: u3.dialog.profile, value: profile },
      { label: u3.dialog.mode, value: (mode ?? "?").toUpperCase(), tone: mode === "live" ? "danger" : mode === "live_micro" ? "warn" : undefined },
      { label: a1.runNow.nextFact, value: ap.next_cycle_at ? `${fmtDateTime(ap.next_cycle_at)} WIB` : a1.nextNone },
    ],
    confirmLabel: a1.runNow.confirm,
    run: (a) => apiA1.runNow(profile, a),
    invalidate: [qkA1.autopilot(profile), ["u2", "audit", profile]],
  };
}

function Status({ ap }: { ap: Autopilot }) {
  const chip = stateChip(ap.state);
  return (
    <dl className="kv m-0 [&_dd]:text-left">
      <dt>{a1.stateLabel}</dt>
      <dd className="flex flex-wrap items-baseline gap-x-1">
        <StateChip state={ap.state} />
        <span className={chip.tone === "danger" ? "text-loss" : "text-muted"}>{stateText(ap.state)}</span>
      </dd>
      {ap.reason ? (
        <>
          <dt>{a1.reason}</dt>
          <dd className={`[overflow-wrap:anywhere] ${ap.state === "halted" ? "font-bold text-loss" : "text-fg"}`} data-testid="autopilot-reason">
            {ap.reason}
          </dd>
        </>
      ) : null}
      <dt>{a1.since}</dt>
      <dd>{fmtDateTime(ap.since)} WIB</dd>
      <dt>{a1.next}</dt>
      <dd data-testid="autopilot-next">{ap.state === "on" && ap.next_cycle_at ? `${fmtDateTime(ap.next_cycle_at)} WIB` : a1.nextNone}</dd>
    </dl>
  );
}

function Quota({ ap }: { ap: Autopilot }) {
  const q = ap.quota;
  if (ap.dev_mode) {
    return (
      <div data-testid="autopilot-quota">
        <div className="text-muted">── {a1.quota}</div>
        <p className="m-0" data-testid="autopilot-dev-mode">{a1.devMode}</p>
      </div>
    );
  }
  return (
    <div data-testid="autopilot-quota">
      <div className="text-muted">── {a1.quota}</div>
      <dl className="kv m-0 [&_dd]:text-left">
        <dt>{a1.actions}</dt>
        <dd>
          <Meter used={String(q.actions_used)} limit={String(q.actions_max)} label={a1.actions} cells={12} caption={quotaText(q.actions_used, q.actions_max)} />
        </dd>
        <dt>{a1.backtests}</dt>
        <dd>
          <Meter used={String(q.backtests_used)} limit={String(q.backtests_max)} label={a1.backtests} cells={12} caption={quotaText(q.backtests_used, q.backtests_max)} />
        </dd>
      </dl>
    </div>
  );
}

const ROW = "flex flex-wrap gap-x-1 min-w-0 md:grid md:grid-cols-[17ch_10ch_minmax(8ch,18ch)_13ch_minmax(0,1fr)]";

function Head({ d }: { d: AutopilotDecision }) {
  // System rows (skip, halt, off, invalid_output, restart) are bookkeeping, not model proposals.
  const system = isSystemRow(d);
  return (
    <span className={`${ROW} ${system ? "text-muted" : ""}`} data-testid="decision-row" data-verdict={d.verdict} data-system={system ? "true" : undefined}>
      <span className="text-muted">{fmtDateTime(d.at)}</span>
      <span className={system ? "italic text-muted" : "text-bright"}>{actionWord(d.action)}</span>
      <span className="min-w-0 truncate">{d.strategy ?? "-"}</span>
      <span>
        <Tag kind={system ? "skip" : verdictTag(d.verdict)} label={verdictWord(d.verdict)} />
      </span>
      <span className="min-w-0 basis-full text-muted md:truncate">{reasonText(d)}</span>
    </span>
  );
}

function Detail({ d }: { d: AutopilotDecision }) {
  const lines = paramLines(d.params);
  return (
    <dl className="kv m-0 [&_dd]:text-left" data-testid="decision-detail">
      <dt>{a1.detail.cycle}</dt>
      <dd className="[overflow-wrap:anywhere]">
        {d.cycle_id} <span className="text-muted">· {a1.detail.id} {String(d.id)}</span>
      </dd>
      <dt>{a1.cols.reason}</dt>
      <dd className="whitespace-pre-wrap [overflow-wrap:anywhere]">{d.reason ?? "-"}</dd>
      <dt>{a1.detail.params}</dt>
      <dd>
        {lines.length === 0 ? (
          <span className="text-muted">{a1.detail.noParams}</span>
        ) : (
          <ul className="m-0 list-none p-0">
            {lines.map((l) => (
              <li key={l} className="[overflow-wrap:anywhere]">
                {l}
              </li>
            ))}
          </ul>
        )}
      </dd>
      {d.detail ? (
        <>
          <dt>{a1.detail.detail}</dt>
          <dd className={`whitespace-pre-wrap [overflow-wrap:anywhere] ${d.verdict === "rejected" || d.verdict === "failed" ? "text-loss" : ""}`}>{d.detail}</dd>
        </>
      ) : null}
    </dl>
  );
}

function Decisions({ items }: { items: readonly AutopilotDecision[] }) {
  if (items.length === 0) return <Empty>{a1.decisionsEmpty}</Empty>;
  return (
    <div data-testid="autopilot-decisions">
      <div className="text-muted">
        ── {a1.decisions} <span>({fmt(a1.decisionsCount, { n: items.length })})</span>
      </div>
      <div className="hidden pl-[3ch] text-muted md:grid md:grid-cols-[17ch_10ch_minmax(8ch,18ch)_13ch_minmax(0,1fr)] md:gap-x-1" aria-hidden="true">
        <span>{a1.cols.at}</span>
        <span>{a1.cols.action}</span>
        <span>{a1.cols.strategy}</span>
        <span>{a1.cols.verdict}</span>
        <span>{a1.cols.reason}</span>
      </div>
      <ExpandList label={a1.decisions} items={items} itemKey={decisionKey} grid="grid-cols-[2ch_minmax(0,1fr)]" head={(d) => <Head d={d} />} detail={(d) => <Detail d={d} />} />
    </div>
  );
}

export function OffButton({ profile, ap }: { profile: string; ap: Autopilot | null }) {
  const actions = useActions();
  const actor = useActor(profile);
  const { pollS } = useCurrentProfile();
  const mode = (useOverview(profile, pollS).data?.data.mode ?? null) as Mode | null;
  if (ap && !canTurnOff(ap.state)) return null;
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <div>
        <button type="button" className="btn btn-outline-danger" disabled={!actor.canAct} onClick={() => actions.open(offSpec(profile, mode, ap))}>
          {a1.off.button}…
        </button>
      </div>
      <Identity actor={actor} />
    </div>
  );
}

export function RunNowButton({ profile, ap }: { profile: string; ap: Autopilot }) {
  const actions = useActions();
  const actor = useActor(profile);
  const { pollS } = useCurrentProfile();
  const mode = (useOverview(profile, pollS).data?.data.mode ?? null) as Mode | null;
  const blocked = runNowBlock(ap);
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <div>
        <button type="button" className="btn" disabled={!actor.canAct || blocked !== null} aria-describedby={blocked ? "run-now-blocked" : undefined} onClick={() => actions.open(runNowSpec(profile, mode, ap))}>
          {a1.runNow.button}…
        </button>
      </div>
      {blocked ? (
        <p id="run-now-blocked" className="m-0 text-muted" data-testid="run-now-blocked">
          {blocked}
        </p>
      ) : null}
    </div>
  );
}

function Body({ profile, ap }: { profile: string; ap: Autopilot }) {
  return (
    <div className="flex flex-col gap-[0.5lh]">
      <div className="grid gap-x-3 gap-y-[0.25lh] lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <Status ap={ap} />
        <Quota ap={ap} />
      </div>
      <div className="flex flex-wrap items-start gap-x-3 gap-y-[0.25lh]">
        <OffButton profile={profile} ap={ap} />
        <RunNowButton profile={profile} ap={ap} />
      </div>
      <p className="m-0 text-muted">
        {a1.guardNote}{" "}
        <Link to={`/pengaturan/${encodeURIComponent(profile)}#section-autopilot`} className="text-pri">
          {a1.settingsLink} →
        </Link>
      </p>
      <Decisions items={ap.decisions} />
    </div>
  );
}

export function AutopilotPane({ profile }: { profile: string }) {
  const q = useAutopilot(profile);
  const na = q.error instanceof ApiError && (q.error.status === 404 || q.error.status === 503);
  const ap = q.data?.data;
  return (
    <Pane title={a1.pane} id="autopilot" aside={ap ? <StateChip state={ap.state} testId="autopilot-state-aside" /> : null}>
      {q.isPending ? <Skeleton lines={4} /> : null}
      {na ? <NotAvailable>{a1.na}</NotAvailable> : null}
      {q.error && !na ? (
        <div className="flex flex-col gap-[0.5lh]">
          <ErrorState error={q.error} onRetry={() => void q.refetch()} />
          {ap ? null : <OffButton profile={profile} ap={null} />}
        </div>
      ) : null}
      {ap ? <Body profile={profile} ap={ap} /> : null}
    </Pane>
  );
}
