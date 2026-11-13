/** Q1 "edge vs acak" pieces shared by the backtest jobs, the strategy view and the promotion view. */
import { useId, useState } from "react";
import { ApiError } from "../../api/client";
import { useBacktestResult, useStrategySignificance } from "../../api/queriesQ1";
import type { BacktestJob } from "../../api/typesU3";
import type { Significance } from "../../api/typesQ1";
import { fmt } from "../../i18n";
import { noteText, q1, sigExplain, sigLabel } from "../../i18n/q1";
import { fmtPct, signOf } from "../../lib/decimal";
import { compareObserved, fmtProb, parseSignificance, parseTrial, pauseAdvised, showsP, sigKind } from "../../lib/significance";
import { fmtDateTime } from "../../lib/time";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, NotAvailable, Skeleton } from "../../ui/States";
import { Tag } from "../../ui/Tag";

const k = q1.keys;

/** The status chip: colour reinforces the word, the word carries the meaning. */
export function SigChip({ status }: { status: string }) {
  return (
    <span data-testid="sig-chip" data-status={status}>
      <Tag kind={sigKind(status)} label={sigLabel(status)} title={q1.word[status] ?? status} />
    </span>
  );
}

function Pct({ v, cls }: { v: string; cls?: string }) {
  const sign = signOf(v);
  const arrow = sign > 0 ? "▲ " : sign < 0 ? "▼ " : "";
  return <span className={cls ?? (sign > 0 ? "up" : sign < 0 ? "down" : "text-bright")}>{`${arrow}${fmtPct(v, 2, true)}`}</span>;
}

/** Observed vs random median/p95, p, p adjusted, trials, sample; notes; seed small. */
export function SigFacts({ s }: { s: Significance }) {
  const p = showsP(s);
  const vsMedian = compareObserved(s);
  return (
    <div className="flex min-w-0 flex-col gap-[0.25lh]" data-testid="sig-facts">
      <p className="m-0 flex flex-wrap items-baseline gap-x-1">
        <SigChip status={s.status} />
        <span className="min-w-0 [overflow-wrap:anywhere]" data-testid="sig-explain">
          {sigExplain(s.status)}
        </span>
      </p>
      <dl className="kv m-0 [&_dd]:text-left">
        <dt>{k.observed}</dt>
        <dd>
          <Pct v={s.observed_pct} /> {vsMedian !== 0 ? <span className="text-muted">({vsMedian > 0 ? q1.aboveMedian : q1.belowMedian})</span> : null}
        </dd>
        <dt>{k.median}</dt>
        <dd>
          <Pct v={s.random_median_pct} cls="text-bright" />
        </dd>
        <dt>{k.p95}</dt>
        <dd>
          <Pct v={s.random_p95_pct} cls="text-bright" />
        </dd>
        <dt>{k.p}</dt>
        <dd className={p ? "text-bright" : "text-muted"}>{p ? fmtProb(s.p_value) : q1.notEnough}</dd>
        <dt>{k.pAdj}</dt>
        <dd className={p ? "font-bold text-bright" : "text-muted"} data-testid="sig-padj">
          {p ? fmtProb(s.p_adjusted) : q1.notEnough}
        </dd>
        <dt>{k.trials}</dt>
        <dd>{s.trials}</dd>
        <dt>{k.sample}</dt>
        <dd>{fmt(q1.sample, { episodes: s.episodes, trades: s.trades })}</dd>
        {s.excluded > 0 ? (
          <>
            <dt>{k.excluded}</dt>
            <dd className="text-warn">{s.excluded}</dd>
          </>
        ) : null}
      </dl>
      {s.notes.length > 0 ? (
        <ul className="m-0 list-none p-0 text-muted">
          {s.notes.map((n, i) => (
            <li key={`${i}:${n}`} className="[overflow-wrap:anywhere]">
              · {noteText(n)}
            </li>
          ))}
        </ul>
      ) : null}
      <small className="text-muted [overflow-wrap:anywhere]" data-testid="sig-seed">
        {fmt(q1.seed, { seed: s.seed, runs: s.runs })}
      </small>
    </div>
  );
}

function BacktestEdgeBody({ profile, id }: { profile: string; id: string }) {
  const q = useBacktestResult(profile, id, true);
  if (q.isPending) return <Skeleton lines={3} width={40} />;
  if (q.error || !q.data) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />;
  const result = q.data.data.result;
  const sig = parseSignificance(result?.significance);
  const trial = parseTrial(result?.trial);
  return (
    <>
      {sig ? <SigFacts s={sig} /> : <p className="m-0 text-muted">{q1.none}</p>}
      {trial ? <small className="block text-muted">{fmt(q1.trial, { kind: trial.kind, configs: trial.configs })}</small> : null}
      {sig ? <p className="m-0 text-muted">{q1.method}</p> : null}
    </>
  );
}

/**
 * The list endpoint carries only the headline summary; the test lives in the job's full result,
 * fetched when the panel opens (the newest finished job opens by itself).
 */
export function BacktestEdge({ profile, job, defaultOpen }: { profile: string; job: BacktestJob; defaultOpen: boolean }) {
  // null = follow the default, so a job that finishes while shown opens as the newest one.
  const [choice, setChoice] = useState<boolean | null>(null);
  const open = choice ?? defaultOpen;
  const region = useId();
  if (job.status !== "done") return null;
  return (
    <div className="mt-[0.25lh]" data-testid="backtest-edge">
      <button type="button" className="btn btn-sm" aria-expanded={open} aria-controls={region} onClick={() => setChoice(!open)}>
        <span aria-hidden="true">{open ? "▾ " : "▸ "}</span>
        {q1.show}
      </button>
      {open ? (
        <section id={region} aria-label={`${q1.pane} · ${job.id}`} className="mt-[0.25lh] border-l border-line pl-1">
          <BacktestEdgeBody profile={profile} id={job.id} />
        </section>
      ) : null}
    </div>
  );
}

function Window({ title, s }: { title: string; s: Significance | null }) {
  return (
    <div className="min-w-0">
      <div className="text-muted">── {title}</div>
      {s ? <SigFacts s={s} /> : <Empty>{q1.noTrades}</Empty>}
    </div>
  );
}

/** Live significance of the journal trades (paper/shadow/live): all + last 30 trades. */
export function LiveSignificancePane({ profile, name }: { profile: string; name: string }) {
  const q = useStrategySignificance(profile, name);
  const d = q.data?.data;
  const na = q.error instanceof ApiError && (q.error.status === 404 || q.error.status === 503);
  return (
    <Pane title={q1.livePane} id="significance">
      {q.isPending ? <Skeleton lines={3} width={40} /> : null}
      {na ? <NotAvailable>{q1.stateNa}</NotAvailable> : null}
      {q.error && !d && !na ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}
      {d ? (
        <>
          <div className="grid gap-x-3 gap-y-[0.5lh] md:grid-cols-2">
            <Window title={q1.all} s={parseSignificance(d.all)} />
            <Window title={q1.recent} s={parseSignificance(d.recent)} />
          </div>
          <p className="m-0 mt-[0.25lh] text-muted [overflow-wrap:anywhere]">{fmt(q1.computed, { at: fmtDateTime(d.computed_at), trials: d.trials })}</p>
        </>
      ) : null}
    </Pane>
  );
}

/** §3.4 advisory: a sentence and a pointer to the existing pause action, never a pause button. */
export function PauseAdvisory({ profile, name, status, pauseLabel }: { profile: string; name: string; status: string; pauseLabel: string }) {
  const recent = parseSignificance(useStrategySignificance(profile, name).data?.data.recent);
  if (!recent || !pauseAdvised(recent)) return null;
  return (
    <div className="m-0 flex flex-wrap gap-x-1 px-1 tag-warn" role="alert" data-testid="pause-advisory">
      <span className="font-bold whitespace-pre">[{q1.advisoryTitle}]</span>
      <span className="min-w-0 [overflow-wrap:anywhere]">
        {fmt(status === "active" ? q1.advisory : q1.advisoryInactive, { episodes: recent.episodes, p: fmtProb(recent.p_adjusted), pause: pauseLabel, status })}{" "}
        {status === "active" ? (
          <a href="#strategy-control" className="underline">
            {q1.toControl}
          </a>
        ) : null}
      </span>
    </div>
  );
}
