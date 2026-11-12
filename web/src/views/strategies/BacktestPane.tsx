import Big from "big.js";
import { useState } from "react";
import { useActions } from "../../actions/ActionsProvider";
import { Identity } from "../../actions/Identity";
import { useActor } from "../../actions/actor";
import { apiU3 } from "../../api/endpointsU3";
import { isActive, qkU3, useBacktestLimits, useBacktests } from "../../api/queriesU3";
import type { Mode } from "../../api/types";
import type { BacktestJob, BacktestLimits, BacktestResult } from "../../api/typesU3";
import { fmt } from "../../i18n";
import { errorText, u3 } from "../../i18n/u3";
import { defaultRange, progressPct, rangeProblem } from "../../lib/backtest";
import { fmtNum, fmtPct } from "../../lib/decimal";
import { fmtDateTime } from "../../lib/time";
import { blocks } from "../../ui/Meter";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, Skeleton } from "../../ui/States";
import { Tag, type TagKind } from "../../ui/Tag";

const t = u3.backtest;
const STATUS_TAG: Record<string, TagKind> = { queued: "info", running: "info", done: "ok", failed: "fail", cancelled: "off" };

function pctText(v: string | null): string {
  return v === null ? "-" : fmtPct(v, 2);
}

export function ResultGrid({ r }: { r: BacktestResult }) {
  const ret = r.total_return_pct;
  const rows: [string, string, string?][] = [
    [t.result.total_return_pct, ret === null ? "-" : `${ret.startsWith("-") ? "▼" : "▲"} ${pctText(ret)}`, ret?.startsWith("-") ? "down" : "up"],
    [t.result.max_drawdown_pct, pctText(r.max_drawdown_pct)],
    [t.result.trades, String(r.trades)],
    [t.result.win_rate, r.win_rate === null ? "-" : fmtPct(new Big(r.win_rate).times(100).toFixed(), 1)],
    [t.result.sharpe, r.sharpe === null ? "-" : fmtNum(r.sharpe)],
    [t.result.profit_factor, r.profit_factor === null ? "-" : fmtNum(r.profit_factor)],
    [t.result.fees, r.fees === null ? "-" : `${fmtNum(r.fees)} ${r.base_currency}`],
    [t.result.final_equity, r.final_equity === null ? "-" : `${fmtNum(r.final_equity)} ${r.base_currency}`],
  ];
  return (
    <dl className="result-grid m-0">
      {rows.map(([k, v, cls]) => (
        <div key={k} className="flex justify-between gap-1">
          <dt className="text-muted">{k}</dt>
          <dd className={`m-0 ${cls ?? "text-bright"}`}>{v}</dd>
        </div>
      ))}
    </dl>
  );
}

function Progress({ job }: { job: BacktestJob }) {
  const pct = progressPct(job.progress);
  if (job.status === "queued") return <span className="text-info">{t.queued}</span>;
  if (pct === null) return <span className="text-muted">…</span>;
  const b = blocks(pct, 20);
  return (
    <span role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct} aria-label={t.progress}>
      <span className="text-muted">[</span>
      <span className="text-info">{b.full}</span>
      <span className="text-line">{b.empty}</span>
      <span className="text-muted">]</span> {pct}%
    </span>
  );
}

function Job({ job, onCancel, canAct }: { job: BacktestJob; onCancel: (j: BacktestJob) => void; canAct: boolean }) {
  return (
    <li className="border-b border-dashed border-line py-[0.25lh] last:border-b-0" data-testid="backtest-job">
      <div className="flex flex-wrap items-center gap-x-1">
        <Tag kind={STATUS_TAG[job.status] ?? "info"} label={t.status[job.status] ?? job.status.toUpperCase()} />
        <span className="text-bright">
          {job.params.from} → {job.params.to}
        </span>
        <span className="text-muted">{job.params.timeframe ?? t.default}</span>
        <span className="text-muted">· {fmtDateTime(job.created_at)}</span>
        <span className="text-muted">· {fmt(t.by, { actor: job.actor })}</span>
        {isActive(job) ? (
          <button type="button" className="btn btn-sm ml-auto" disabled={!canAct} onClick={() => onCancel(job)}>
            {t.cancel}…
          </button>
        ) : null}
      </div>
      {isActive(job) ? <Progress job={job} /> : null}
      {job.status === "failed" && job.error_code ? <p className="m-0 text-loss">{fmt(t.errorCode, { text: errorText(job.error_code) })}</p> : null}
      {job.status === "done" && job.result ? <ResultGrid r={job.result} /> : null}
    </li>
  );
}

function Form({ limits, onStart, busy, canAct }: { limits: BacktestLimits | null; onStart: (p: { from: string; to: string; timeframe?: string }) => void; busy: boolean; canAct: boolean }) {
  const [range, setRange] = useState(() => defaultRange(limits));
  const [tf, setTf] = useState("");
  const problem = rangeProblem(range.from, range.to, limits);
  const problemText = problem ? fmt(t.rangeProblems[problem] ?? problem, { days: limits?.max_days ?? "-", min: limits?.min_from ?? "-" }) : null;
  return (
    <form
      className="flex flex-col gap-[0.25lh]"
      onSubmit={(e) => {
        e.preventDefault();
        if (!problem) onStart({ from: range.from, to: range.to, ...(tf ? { timeframe: tf } : {}) });
      }}
      aria-label={t.form}
    >
      <div className="flex flex-wrap items-end gap-x-2 gap-y-[0.25lh]">
        <label className="flex flex-col">
          <span className="text-muted">{t.from}</span>
          <input type="date" className="tui-input" value={range.from} min={limits?.min_from ?? undefined} onChange={(e) => setRange((r) => ({ ...r, from: e.target.value }))} required />
        </label>
        <label className="flex flex-col">
          <span className="text-muted">{t.to}</span>
          <input type="date" className="tui-input" value={range.to} onChange={(e) => setRange((r) => ({ ...r, to: e.target.value }))} required />
        </label>
        <label className="flex flex-col">
          <span className="text-muted">{t.timeframe}</span>
          <select className="tui-input" value={tf} onChange={(e) => setTf(e.target.value)}>
            <option value="">{t.default}</option>
            {(limits?.timeframes ?? []).map((x) => (
              <option key={x} value={x}>
                {x}
              </option>
            ))}
          </select>
        </label>
        <button type="submit" className="btn btn-pri" disabled={!canAct || busy || problem !== null}>
          {t.start}…
        </button>
      </div>
      {problemText ? <p className="m-0 text-warn">{problemText}</p> : null}
      {busy ? <p className="m-0 text-info">{t.atCap}</p> : null}
      {limits && !busy ? <p className="m-0 text-muted">{fmt(t.limits, { days: limits.max_days, running: limits.max_running })}</p> : null}
    </form>
  );
}

/** Backtests of one strategy: run form (within the server limits), jobs with progress, results. */
export function BacktestPane({ profile, name, mode }: { profile: string; name: string; mode: Mode | null }) {
  const actions = useActions();
  const actor = useActor();
  const jobs = useBacktests(profile, name);
  const limits = useBacktestLimits(profile);
  const items = jobs.data?.items ?? [];
  const running = items.filter(isActive).length;
  const atCap = limits.data ? running >= limits.data.data.max_running : false;
  const invalidate = [qkU3.backtests(profile, name), ["u2", "audit", profile]] as const;

  const start = (p: { from: string; to: string; timeframe?: string }) =>
    actions.open({
      kind: "backtest_start",
      profile,
      mode,
      title: fmt(t.titleStart, { name }),
      effect: fmt(t.effectStart, { name, from: p.from, to: p.to }),
      facts: [
        { label: u3.dialog.profile, value: profile },
        { label: u3.dialog.strategy, value: name },
        { label: t.from, value: `${p.from} → ${p.to}` },
        { label: t.timeframe, value: p.timeframe ?? t.default },
      ],
      confirmLabel: t.start,
      run: (args) => apiU3.backtestStart(profile, { strategy: name, ...p }, args),
      invalidate,
    });
  const cancel = (j: BacktestJob) =>
    actions.open({
      kind: "backtest_cancel",
      profile,
      mode,
      title: fmt(t.titleCancel, { id: j.id }),
      effect: fmt(t.effectCancel, { id: j.id }),
      facts: [
        { label: u3.dialog.profile, value: profile },
        { label: u3.dialog.strategy, value: name },
        { label: t.from, value: `${j.params.from} → ${j.params.to}` },
      ],
      confirmLabel: t.cancel,
      run: (args) => apiU3.backtestCancel(profile, j.id, args),
      invalidate,
    });

  return (
    <Pane title={t.pane} id="backtest" aside={items.length ? <span>{items.length}</span> : null}>
      <div className="grid gap-x-3 gap-y-[0.5lh] lg:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
        <div className="flex min-w-0 flex-col gap-[0.5lh]">
          {limits.isPending ? <Skeleton lines={1} width={40} /> : <Form key={limits.data ? "l" : "n"} limits={limits.data?.data ?? null} onStart={start} busy={atCap} canAct={actor.canAct} />}
          <Identity actor={actor} />
          <p className="m-0 text-muted">
            <span aria-hidden="true">※ </span>
            {t.disclaimer}
          </p>
        </div>
        <div className="min-w-0">
          <div className="text-muted">── {t.jobs}</div>
          {jobs.isPending ? <Skeleton lines={2} width={50} /> : null}
          {jobs.error && !jobs.data ? <ErrorState error={jobs.error} onRetry={() => void jobs.refetch()} /> : null}
          {jobs.data && items.length === 0 ? <Empty>{t.none}</Empty> : null}
          {items.length > 0 ? (
            <ul className="m-0 list-none p-0">
              {items.map((j) => (
                <Job key={j.id} job={j} onCancel={cancel} canAct={actor.canAct} />
              ))}
            </ul>
          ) : null}
        </div>
      </div>
    </Pane>
  );
}
