import { useState } from "react";
import { Link } from "react-router";
import { u4s } from "../../i18n/u4strategy";
import { useActions } from "../../actions/ActionsProvider";
import { Identity } from "../../actions/Identity";
import { useActor } from "../../actions/actor";
import { ApiError } from "../../api/client";
import { apiU3, type BacktestParams } from "../../api/endpointsU3";
import { isActive, qkU3, useBacktests } from "../../api/queriesU3";
import type { Mode } from "../../api/types";
import type { BacktestJob } from "../../api/typesU3";
import { fmt } from "../../i18n";
import { u3 } from "../../i18n/u3";
import { defaultRange, fmtDuration, formProblem, type BacktestForm } from "../../lib/backtest";
import { fmtNum, fmtPct, signOf } from "../../lib/decimal";
import { fmtDateTime } from "../../lib/time";
import { Pane } from "../../ui/Pane";
import { BacktestEdge } from "../q1/Significance";
import { Empty, ErrorState, NotAvailable, Skeleton } from "../../ui/States";
import { Tag, type TagKind } from "../../ui/Tag";
import { useNow } from "../../ui/useNow";

const t = u3.backtest;
const STATUS_TAG: Record<string, TagKind> = { queued: "info", running: "info", done: "ok", failed: "fail", cancelled: "off", timeout: "fail", interrupted: "warn" };
const SUMMARY_ORDER = ["net_return_pct", "max_drawdown_pct", "sharpe", "trades", "win_rate_pct"];

function summaryValue(key: string, v: string): { text: string; cls: string } {
  if (key === "net_return_pct") {
    const sign = signOf(v);
    return { text: `${sign < 0 ? "▼" : sign > 0 ? "▲" : ""} ${fmtPct(v, 2)}`.trim(), cls: sign < 0 ? "down" : sign > 0 ? "up" : "text-bright" };
  }
  if (key.endsWith("_pct")) return { text: fmtPct(v, 2), cls: "text-bright" };
  return { text: fmtNum(v), cls: "text-bright" };
}

/** Bookkeeping flags in the job summary that are not results (review L2: `trial_recorded`). */
const SUMMARY_HIDDEN = new Set(["trial_recorded"]);

export function Summary({ s }: { s: Record<string, string> }) {
  const keys = [...SUMMARY_ORDER.filter((k) => k in s), ...Object.keys(s).filter((k) => !SUMMARY_ORDER.includes(k) && !SUMMARY_HIDDEN.has(k))];
  return (
    <dl className="result-grid m-0">
      {keys.map((k) => {
        const v = summaryValue(k, s[k] ?? "");
        return (
          <div key={k} className="flex justify-between gap-1">
            <dt className="text-muted">{t.summary[k] ?? k}</dt>
            <dd className={`m-0 ${v.cls}`}>{v.text}</dd>
          </div>
        );
      })}
    </dl>
  );
}

function paramsText(p: Record<string, unknown>): string {
  const range = `${String(p.from ?? "?")} → ${String(p.to ?? "?")}`;
  const extra = ["train", "test", "fee_bps", "slippage_bps", "version_id"].filter((k) => p[k] !== undefined && p[k] !== null).map((k) => `${k} ${String(p[k])}`);
  return [range, ...extra].join(" · ");
}

function Job({ profile, job, onCancel, canAct, now, edgeOpen }: { profile: string; job: BacktestJob; onCancel: (j: BacktestJob) => void; canAct: boolean; now: number; edgeOpen: boolean }) {
  const running = job.status === "running" && job.started_at ? (now - Date.parse(job.started_at)) / 1000 : null;
  return (
    <li className="border-b border-dashed border-line py-[0.25lh] last:border-b-0" data-testid="backtest-job">
      <div className="flex flex-wrap items-center gap-x-1">
        <Tag kind={STATUS_TAG[job.status] ?? "info"} label={t.status[job.status] ?? job.status.slice(0, 4).toUpperCase()} title={t.statusWord[job.status] ?? job.status} />
        <span className="text-info">{job.mode}</span>
        <span className="text-bright">{paramsText(job.params)}</span>
        {isActive(job) ? (
          <button type="button" className="btn btn-sm ml-auto" disabled={!canAct} onClick={() => onCancel(job)}>
            {t.cancel}…
          </button>
        ) : null}
      </div>
      <div className="text-muted">
        {fmtDateTime(job.created_at)}
        {job.requested_by ? ` · ${fmt(t.by, { who: [job.requested_by, job.node].filter(Boolean).join(" · ") })}` : ""}
        {running !== null ? (
          <span className="text-info">
            {" "}
            · {fmt(t.running, { t: fmtDuration(running) })}
            <span className="cursor-block ml-1" aria-hidden="true" />
          </span>
        ) : job.elapsed_s !== null ? (
          ` · ${fmtDuration(job.elapsed_s)}`
        ) : (
          ""
        )}
      </div>
      {job.error ? <p className="m-0 text-loss [overflow-wrap:anywhere]">{job.error}</p> : null}
      {job.summary ? <Summary s={job.summary} /> : null}
      <BacktestEdge profile={profile} job={job} defaultOpen={edgeOpen} />
    </li>
  );
}

function Form({ onStart, disabled, busy }: { onStart: (f: BacktestForm) => void; disabled: boolean; busy: boolean }) {
  const [f, setF] = useState<BacktestForm>(() => ({ mode: "run", ...defaultRange(), train: "90d", test: "30d" }));
  const problem = formProblem(f);
  const set = (patch: Partial<BacktestForm>) => setF((cur) => ({ ...cur, ...patch }));
  return (
    <form
      className="flex flex-col gap-[0.25lh]"
      aria-label={t.form}
      onSubmit={(e) => {
        e.preventDefault();
        if (!problem) onStart(f);
      }}
    >
      <div className="flex flex-wrap items-end gap-x-2 gap-y-[0.25lh]">
        <label className="flex flex-col">
          <span className="text-muted">{t.mode}</span>
          <select className="tui-input" value={f.mode} onChange={(e) => set({ mode: e.target.value === "walkforward" ? "walkforward" : "run" })}>
            <option value="run">{t.modes.run}</option>
            <option value="walkforward">{t.modes.walkforward}</option>
          </select>
        </label>
        <label className="flex flex-col">
          <span className="text-muted">{t.from}</span>
          <input type="date" className="tui-input" value={f.from} onChange={(e) => set({ from: e.target.value })} required />
        </label>
        <label className="flex flex-col">
          <span className="text-muted">{t.to}</span>
          <input type="date" className="tui-input" value={f.to} onChange={(e) => set({ to: e.target.value })} required />
        </label>
        {f.mode === "walkforward" ? (
          <>
            <label className="flex flex-col">
              <span className="text-muted">{t.train}</span>
              <input className="tui-input w-[9ch]" value={f.train} onChange={(e) => set({ train: e.target.value.trim() })} />
            </label>
            <label className="flex flex-col">
              <span className="text-muted">{t.test}</span>
              <input className="tui-input w-[9ch]" value={f.test} onChange={(e) => set({ test: e.target.value.trim() })} />
            </label>
          </>
        ) : null}
        <button type="submit" className="btn btn-pri" disabled={disabled || busy || problem !== null}>
          {t.start}…
        </button>
      </div>
      {problem ? <p className="m-0 text-warn">{t.rangeProblems[problem] ?? problem}</p> : null}
      {busy ? <p className="m-0 text-info">{t.busy}</p> : null}
      <p className="m-0 text-muted">{t.rules}</p>
    </form>
  );
}

const toParams = (name: string, f: BacktestForm, versionId: number | null = null): BacktestParams => ({
  strategy: name,
  mode: f.mode,
  from: f.from,
  to: f.to,
  ...(f.mode === "walkforward" ? { train: f.train, test: f.test } : {}),
  ...(versionId !== null ? { version_id: versionId } : {}),
});

/** Backtests of one strategy: run form (server rules), persisted jobs with live elapsed time, cancel. */
export function BacktestPane({ profile, name, mode, versionId = null }: { profile: string; name: string; mode: Mode | null; versionId?: number | null }) {
  const actions = useActions();
  const actor = useActor(profile);
  const now = useNow(1000);
  const jobs = useBacktests(profile, name);
  const all = useBacktests(profile, "");
  const items = jobs.data?.items ?? [];
  const busy = (all.data?.items ?? items).some(isActive);
  const newestDone = items.find((j) => j.status === "done")?.id ?? null;
  const na = jobs.error instanceof ApiError && jobs.error.status === 503;
  const invalidate = [["u3", "backtests", profile], ["u2", "strategy", profile, name], ["u2", "audit", profile]] as const;

  const start = (f: BacktestForm) =>
    actions.open({
      kind: "backtest",
      profile,
      mode,
      title: fmt(t.titleStart, { name }),
      effect: fmt(t.effectStart, { name, mode: f.mode, from: f.from, to: f.to }),
      facts: [
        { label: u3.dialog.profile, value: profile },
        { label: u3.dialog.strategy, value: name },
        { label: t.mode, value: t.modes[f.mode] ?? f.mode },
        { label: t.from, value: paramsText(toParams(name, f) as unknown as Record<string, unknown>) },
        ...(versionId !== null ? [{ label: u4s.dialog.version, value: `#${versionId}`, tone: "warn" as const }] : []),
      ],
      rules: versionId !== null ? <p className="m-0 text-muted">{fmt(u4s.backtestVersion, { id: versionId })}</p> : undefined,
      confirmLabel: t.start,
      run: (a) => apiU3.backtest(profile, toParams(name, f, versionId), a),
      invalidate,
    });
  const cancel = (j: BacktestJob) =>
    actions.open({
      kind: "backtest-cancel",
      profile,
      mode,
      title: fmt(t.titleCancel, { id: j.id }),
      effect: fmt(t.effectCancel, { id: j.id }),
      facts: [
        { label: u3.dialog.profile, value: profile },
        { label: u3.dialog.strategy, value: name },
        { label: t.mode, value: `${j.mode} · ${paramsText(j.params)}` },
      ],
      confirmLabel: t.cancel,
      run: (a) => apiU3.backtestCancel(profile, j.id, a),
      invalidate: [...invalidate, qkU3.backtests(profile, name)],
    });

  return (
    <Pane title={t.pane} id="backtest" aside={items.length ? <span>{items.length}</span> : null}>
      <div className="grid gap-x-3 gap-y-[0.5lh] lg:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
        <div className="flex min-w-0 flex-col gap-[0.5lh]">
          {versionId !== null ? (
            <p className="m-0 text-warn" data-testid="backtest-version">
              {fmt(u4s.backtestVersion, { id: versionId })}{" "}
              <Link to={`/strategi/${encodeURIComponent(profile)}/${encodeURIComponent(name)}#backtest`} className="text-pri">
                {u4s.backtestVersionClear}
              </Link>
            </p>
          ) : null}
          <Form onStart={start} disabled={!actor.canAct} busy={busy} />
          <Identity actor={actor} />
          <p className="m-0 text-muted">
            <span aria-hidden="true">※ </span>
            {t.disclaimer}
          </p>
        </div>
        <div className="min-w-0">
          <div className="text-muted">── {t.jobs}</div>
          {jobs.isPending ? <Skeleton lines={2} width={50} /> : null}
          {na ? <NotAvailable>{t.stateNa}</NotAvailable> : null}
          {jobs.error && !jobs.data && !na ? <ErrorState error={jobs.error} onRetry={() => void jobs.refetch()} /> : null}
          {jobs.data && items.length === 0 ? <Empty>{t.none}</Empty> : null}
          {items.length > 0 ? (
            <ul className="m-0 list-none p-0">
              {items.map((j) => (
                <Job key={j.id} profile={profile} job={j} onCancel={cancel} canAct={actor.canAct} now={now} edgeOpen={j.id === newestDone} />
              ))}
            </ul>
          ) : null}
        </div>
      </div>
    </Pane>
  );
}
