import { useSearchParams } from "react-router";
import { ApiError } from "../../api/client";
import { useJobs, useLlmCosts, useOverview, usePipeline } from "../../api/queries";
import { useCurrentProfile } from "../../app/profile";
import { RunPipeline } from "./RunPipeline";
import { usePipelineRun } from "../../api/queriesU2";
import type { PipelineRun } from "../../api/types";
import type { PipelineRunDetail, RunTask } from "../../api/typesU2";
import { fmt } from "../../i18n";
import { u2 } from "../../i18n/u2";
import { dagRows } from "../../lib/dag";
import { fmtUsdSmall } from "../../lib/decimal";
import { fmtAgeSeconds, fmtClock, fmtDateTime } from "../../lib/time";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, NotAvailable, Skeleton } from "../../ui/States";
import { Tag, type TagKind } from "../../ui/Tag";
import { useListCursor } from "../../ui/useListCursor";

const t = u2.research;

/** Status glyph + colour; the status word is also printed, so colour is never the only cue. */
export const TASK_GLYPH: Record<string, [string, string]> = {
  done: ["✓", "text-profit"],
  running: ["●", "text-info"],
  claimed: ["●", "text-info"],
  failed: ["✗", "text-loss"],
  pending: ["·", "text-muted"],
  ready: ["○", "text-fg"],
  blocked: ["⊘", "text-warn"],
  cancelled: ["–", "text-muted"],
};
const RUN_TAG: Record<string, [TagKind, string | undefined]> = { done: ["ok", undefined], running: ["info", "RUN"], failed: ["fail", undefined], cancelled: ["skip", "STOP"] };

function RunTag({ status }: { status: string }) {
  const [kind, label] = RUN_TAG[status] ?? ["info", status.slice(0, 4).toUpperCase()];
  return <Tag kind={kind} label={label} />;
}

function RunList({ runs, selected, onSelect }: { runs: readonly PipelineRun[]; selected: string | null; onSelect: (id: string) => void }) {
  const cursor = useListCursor(runs.length, (i) => runs[i] && onSelect(runs[i].id));
  return (
    <ol className="m-0 list-none p-0" aria-label={t.runs} onKeyDown={cursor.onKeyDown}>
      {runs.map((r, i) => {
        const on = r.id === selected;
        return (
          <li key={r.id} data-row>
            <button
              type="button"
              tabIndex={i === cursor.index ? 0 : -1}
              aria-current={on ? "true" : undefined}
              onClick={() => {
                cursor.setIndex(i);
                onSelect(r.id);
              }}
              onFocus={() => cursor.setIndex(i)}
              className={`focus-inset grid w-full cursor-pointer grid-cols-[7ch_minmax(0,1fr)] items-baseline gap-x-1 border-0 bg-transparent p-0 text-left font-[inherit] text-fg hover:bg-bg-2 ${on ? "bg-bg-2 shadow-[inset_2px_0_0_var(--pri)]" : ""}`}
            >
              <RunTag status={r.status} />
              <span className="min-w-0 truncate">
                <span className={on ? "text-bright" : ""}>{r.name}</span> <span className="text-muted">{r.id} · {fmtDateTime(r.created_at)}</span>
              </span>
            </button>
          </li>
        );
      })}
    </ol>
  );
}

function TaskRow({ task, prefix, joins }: { task: RunTask; prefix: string; joins: string[] }) {
  const [glyph, cls] = TASK_GLYPH[task.status] ?? ["?", "text-warn"];
  return (
    <li className="tree-row border-b border-dashed border-line py-[0.1lh] last:border-0">
      <span className="min-w-0">
        <span className="tree-prefix" aria-hidden="true">
          {prefix}
        </span>
        <span className={cls} aria-hidden="true">
          {glyph}
        </span>{" "}
        <span className="font-bold text-bright">{task.key}</span> <span className="text-muted">{task.kind}</span>{" "}
        <span className={cls}>{task.status}</span>
        {joins.length > 0 ? <span className="text-muted"> · {fmt(t.joins, { list: joins.join(", ") })}</span> : null}
        {task.tolerate_failed ? <span className="text-muted" title={t.tolerate}> · ⊕</span> : null}
        {task.error ? <span className="block pl-[2ch] text-loss [overflow-wrap:anywhere]">{task.error}</span> : null}
      </span>
      <span className="whitespace-nowrap text-right text-muted">
        {task.attempts > 1 ? <span className="text-warn">{fmt(t.attempts, { a: task.attempts, m: task.max_attempts })} </span> : null}
        <span title={t.queued}>{task.elapsed_s !== null ? fmtAgeSeconds(task.elapsed_s) : "…"}</span>
      </span>
    </li>
  );
}

function Proposal({ task }: { task: RunTask }) {
  if (!task.proposal) return null;
  return (
    <div className="mt-[0.25lh] border border-dashed border-line-strong p-[0.5ch]">
      <div className="flex flex-wrap items-center gap-x-1">
        <span className="tag tag-warn">[{t.proposalLabel}]</span>
        <span className="text-muted">
          {t.proposal} · {task.key} · {task.proposal.label}
        </span>
      </div>
      <p className="m-0 whitespace-pre-wrap text-fg [overflow-wrap:anywhere]">“{task.proposal.text}”</p>
      <p className="m-0 text-muted">{t.proposalNote}</p>
    </div>
  );
}

function RunDetail({ d }: { d: PipelineRunDetail }) {
  const rows = dagRows(d.tasks.map((task) => ({ ...task, deps: task.depends_on })));
  const proposals = d.tasks.filter((task) => task.proposal);
  return (
    <div>
      <div className="flex flex-wrap items-baseline gap-x-1">
        <RunTag status={d.status} />
        <span className="font-bold text-bright">{d.name}</span>
        <span className="text-muted">
          {d.id} · {t.trigger[d.trigger_kind] ?? d.trigger_kind} ({d.trigger}) · {fmtDateTime(d.created_at)}
          {d.elapsed_s !== null ? ` · ${fmt(t.elapsed, { d: fmtAgeSeconds(d.elapsed_s) })}` : ""}
        </span>
      </div>
      <div className="text-muted">
        {fmt(t.tasks, { n: d.tasks.length })}:{" "}
        {Object.entries(d.counts).map(([k, v]) => (
          <span key={k} className="mr-1 whitespace-nowrap">
            <span className={(TASK_GLYPH[k] ?? ["", ""])[1]}>{k}</span> {v}
          </span>
        ))}
      </div>
      <ul className="m-0 mt-[0.25lh] list-none p-0" aria-label={t.dag}>
        {rows.map((r) => (
          <TaskRow key={r.node.id} task={r.node} prefix={r.prefix} joins={r.joins} />
        ))}
      </ul>
      {proposals.map((task) => (
        <Proposal key={task.id} task={task} />
      ))}
    </div>
  );
}

function CostNote({ profile, task }: { profile: string; task: string }) {
  const q = useLlmCosts(profile, "7d");
  const row = q.data?.data.by_task.find((x) => x.task === task);
  return <p className="m-0 mt-[0.25lh] text-muted">{row ? fmt(t.costNote, { task, usd: fmtUsdSmall(row.cost_usd) }) : fmt(t.costNoteNone, { task })}</p>;
}

function Selected({ profile, id }: { profile: string; id: string }) {
  const q = usePipelineRun(profile, id);
  if (q.isPending) return <Skeleton lines={5} />;
  if (q.error instanceof ApiError && q.error.status === 404) return <NotAvailable>{t.runNotFound}</NotAvailable>;
  if (q.error || !q.data) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />;
  return (
    <>
      <RunDetail d={q.data.data} />
      <CostNote profile={profile} task={q.data.data.cost.llm_task} />
    </>
  );
}

export function PipelinePane({ profile }: { profile: string }) {
  const q = usePipeline(profile);
  // Only pipelines scheduled in config can be run from the web (scheduler jobs named pipeline-<name>).
  const jobs = useJobs(profile).data?.items ?? [];
  const scheduled = [...new Set(jobs.filter((j) => j.name.startsWith("pipeline-")).map((j) => j.name.slice("pipeline-".length)))];
  const { pollS } = useCurrentProfile();
  const mode = useOverview(profile, pollS).data?.data.mode ?? null;
  const [params, setParams] = useSearchParams();
  const board = q.data?.data;
  const selected = params.get("run") ?? board?.runs[0]?.id ?? null;
  const select = (id: string) => setParams((prev) => {
    const next = new URLSearchParams(prev);
    next.set("run", id);
    return next;
  }, { replace: true });
  return (
    <Pane title={t.board} id="pipeline">
      {q.isPending ? <Skeleton lines={5} /> : null}
      {q.error ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}
      {board?.available ? <RunPipeline profile={profile} mode={mode} names={scheduled} onQueued={(id) => (id ? select(id) : undefined)} /> : null}
      {board && !board.available ? <NotAvailable>{board.note ?? t.runsEmpty}</NotAvailable> : null}
      {board?.available && board.runs.length === 0 ? <Empty>{t.runsEmpty}</Empty> : null}
      {board?.available && board.runs.length > 0 ? (
        <div className="grid gap-x-3 gap-y-[0.5lh] lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
          <div className="min-w-0">
            <div className="text-muted">── {t.runs}</div>
            <RunList runs={board.runs} selected={selected} onSelect={select} />
            {board.breakers.length > 0 ? (
              <div className="mt-[0.25lh]">
                <div className="text-muted">── {t.breakers}</div>
                {board.breakers.map((b) => (
                  <div key={b.kind} className="flex flex-wrap gap-x-1">
                    <Tag kind={b.state === "open" ? "fail" : "warn"} label={b.state === "open" ? "OPEN" : "HALF"} />
                    <span>{b.kind}</span>
                    <span className="text-muted">s/d {b.until ? fmtClock(b.until) : "-"}</span>
                  </div>
                ))}
              </div>
            ) : null}
          </div>
          <div className="min-w-0">
            <div className="text-muted">── {t.dag}</div>
            {selected ? <Selected key={selected} profile={profile} id={selected} /> : <Empty>{t.pickRun}</Empty>}
          </div>
        </div>
      ) : null}
    </Pane>
  );
}
