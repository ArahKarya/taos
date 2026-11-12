import { ApiError } from "../../api/client";
import { useJobs, useOverviews, usePipeline, useSession } from "../../api/queries";
import type { Job, PipelineRun, PipelineTask, Session } from "../../api/types";
import { useCurrentProfile } from "../../app/profile";
import { fmt, s } from "../../i18n";
import { feedHealth, reconHealth, TLS_WARN_DAYS } from "../../lib/health";
import { fmtClock, fmtDateTime } from "../../lib/time";
import { ModeBadge } from "../../ui/ModeBadge";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, NotAvailable, QueryView, Skeleton } from "../../ui/States";
import { Table, type Column } from "../../ui/Table";
import { Tag, type TagKind } from "../../ui/Tag";
import { LlmPane } from "./LlmPane";
import { PromotionSummary } from "../promotion/PromotionSummary";

function Services() {
  const { all, pollS } = useCurrentProfile();
  const results = useOverviews(all, pollS);
  return (
    <Pane title={s.system.services} id="services">
      <ul className="m-0 list-none p-0">
        {all.map((profile, i) => {
          const r = results[i];
          const ov = r?.data?.data;
          if (!ov) {
            return (
              <li key={profile} className="flex gap-x-1">
                <span className="text-pri">{profile}</span>
                {r?.error ? <ErrorState error={r.error} onRetry={() => void r.refetch()} /> : <span className="skeleton">░░░░░░░░░░░░</span>}
              </li>
            );
          }
          const recon = reconHealth(ov.reconciliation);
          const feed = feedHealth(ov.market_data);
          const t = ov.market_data.transport;
          return (
            <li key={profile} className="grid grid-cols-[minmax(10ch,14ch)_minmax(0,1fr)] gap-x-2 border-b border-dashed border-line py-[0.15lh] last:border-0 md:grid-cols-[14ch_14ch_minmax(0,1fr)]">
              <span className="truncate text-pri">{profile}</span>
              <span>
                <ModeBadge mode={ov.mode} />
              </span>
              <span className="col-span-2 flex flex-wrap gap-x-2 md:col-span-1">
                <span>
                  {s.overview.daemon} <Tag kind={ov.daemon.running ? "ok" : "fail"} label={ov.daemon.running ? undefined : "DOWN"} />
                  <span className="text-muted"> {ov.daemon.pid && ov.daemon.pid > 0 ? `pid ${ov.daemon.pid}` : ""}</span>
                </span>
                <span>
                  {s.overview.recon} <Tag kind={recon.tag} /> <span className="text-muted">{recon.text}</span>
                </span>
                <span>
                  {s.overview.feed} <Tag kind={feed.tag} /> <span className="text-muted">{t ? `agent ${t.agent} · guardian ${t.guardian}` : feed.text}</span>
                </span>
                <span className="text-muted">venue {ov.venues.map((v) => `${v.name}/${v.market}${v.testnet ? " testnet" : ""}`).join(", ")}</span>
              </span>
            </li>
          );
        })}
      </ul>
    </Pane>
  );
}

function TlsLine({ data }: { data: Session }) {
  if (!data.tls || !data.tls_status) return data.tls ? <Tag kind="ok" /> : <span className="text-muted">off (Tailscale)</span>;
  const t = data.tls_status;
  const warn = t.days_left !== null && t.days_left < TLS_WARN_DAYS;
  return (
    <span className="flex flex-wrap gap-x-1">
      <Tag kind={t.last_reload_error ? "fail" : warn ? "warn" : "ok"} />
      {t.not_after ? <span className={warn ? "text-warn" : "text-muted"}>{fmt(s.system.tlsUntil, { date: fmtDateTime(t.not_after), days: t.days_left ?? "?" })}</span> : null}
      {t.last_reload_error ? <span className="text-loss">{fmt(s.system.tlsReloadError, { msg: t.last_reload_error })}</span> : null}
    </span>
  );
}

function Server() {
  const q = useSession();
  return (
    <Pane title={s.system.server} id="server">
      <QueryView query={q} lines={3}>
        {({ data }) => (
          <dl className="kv m-0 [&_dd]:text-left">
            <dt>{s.auth.label}</dt>
            <dd>
              <span className="text-bright">{s.auth[data.auth]}</span>
              {data.peer ? <span className="text-muted"> · {data.peer}</span> : null}
            </dd>
            <dt>{s.system.version}</dt>
            <dd className="text-bright">{data.server_version}</dd>
            <dt>{s.system.api}</dt>
            <dd>v{data.api_version}</dd>
            <dt>{s.system.tls}</dt>
            <dd>
              <TlsLine data={data} />
            </dd>
            <dt>stream</dt>
            <dd className="text-muted">
              {data.stream.interval_s}s · heartbeat {data.stream.heartbeat_s}s · maks {data.stream.max_duration_s}s
            </dd>
            <dt>polling</dt>
            <dd className="text-muted">{data.poll_interval_s}s</dd>
            <dt>legacy</dt>
            <dd>
              {/* Full page load on purpose: /legacy is server-rendered, outside the SPA. */}
              <a href="/legacy" className="text-pri">
                /legacy
              </a>{" "}
              <span className="text-muted">{s.system.legacy}</span>
            </dd>
          </dl>
        )}
      </QueryView>
    </Pane>
  );
}

const JOB_TAG: Record<string, TagKind> = { ok: "ok", running: "info", error: "fail", missed: "warn", skipped: "skip" };

const jobColumns: Column<Job>[] = [
  { key: "name", label: "job", primary: true, render: (j) => j.name },
  { key: "schedule", label: "jadwal", render: (j) => <span className="text-muted">{j.schedule}</span> },
  { key: "status", label: "status", render: (j) => (j.last_run ? <Tag kind={JOB_TAG[j.last_run.status] ?? "info"} label={j.last_run.status === "running" ? "RUN" : j.last_run.status === "error" ? "FAIL" : undefined} /> : <span className="text-muted">-</span>) },
  { key: "last", label: s.system.last, render: (j) => <span className="text-muted">{j.last_run?.started_at ? fmtDateTime(j.last_run.started_at) : "-"}</span> },
  { key: "next", label: s.system.next, render: (j) => <span>{j.next_run_at ? fmtDateTime(j.next_run_at) : "-"}</span> },
  { key: "attempts", label: "coba", num: true, render: (j) => j.last_run?.attempts ?? "-" },
  { key: "detail", label: "detail", render: (j) => <span className={j.last_run?.status === "error" ? "text-loss" : "text-muted"}>{j.last_run?.detail || ""}</span> },
];

function Jobs({ profile }: { profile: string }) {
  const q = useJobs(profile);
  const na = q.error instanceof ApiError && q.error.status === 503;
  return (
    <Pane title={s.system.jobs} id="jobs" aside={q.data ? <span>{q.data.items.length}</span> : null}>
      {na ? <NotAvailable>{s.system.jobsNa}</NotAvailable> : null}
      {!na ? (
        <QueryView query={q} lines={4} isEmpty={(d) => d.items.length === 0} empty={s.system.jobsEmpty}>
          {(d) => <Table caption={s.system.jobs} columns={jobColumns} rows={d.items} rowKey={(j) => j.name} />}
        </QueryView>
      ) : null}
    </Pane>
  );
}

const TASK_GLYPH: Record<string, [string, string]> = {
  done: ["✓", "text-profit"],
  running: ["●", "text-info"],
  failed: ["✗", "text-loss"],
  pending: ["·", "text-muted"],
};

function TaskChain({ tasks }: { tasks: readonly PipelineTask[] }) {
  return (
    <span className="flex flex-wrap gap-x-1">
      {tasks.map((t, i) => {
        const [glyph, cls] = TASK_GLYPH[t.status] ?? ["?", "text-warn"];
        return (
          <span key={t.id} className="whitespace-nowrap" title={t.error ?? `${t.kind} ${t.attempts}/${t.max_attempts}`}>
            {i > 0 ? <span className="text-muted" aria-hidden="true">─ </span> : null}
            <span className={cls}>{glyph}</span> {t.key}
            <span className="sr-only"> {t.status}</span>
            {t.attempts > 1 ? <span className="text-muted"> {t.attempts}/{t.max_attempts}</span> : null}
          </span>
        );
      })}
    </span>
  );
}

const RUN_TAG: Record<string, TagKind> = { done: "ok", running: "info", failed: "fail", cancelled: "skip" };

function Run({ run }: { run: PipelineRun }) {
  return (
    <li className="border-b border-dashed border-line py-[0.15lh] last:border-0">
      <div className="flex flex-wrap gap-x-1">
        <Tag kind={RUN_TAG[run.status] ?? "info"} label={run.status === "running" ? "RUN" : run.status === "failed" ? "FAIL" : undefined} />
        <span className="text-bright">{run.name}</span>
        <span className="text-muted">
          {run.id} · {run.trigger} · {fmtClock(run.created_at)}
        </span>
      </div>
      <div className="pl-[7ch]">
        <TaskChain tasks={run.tasks} />
      </div>
    </li>
  );
}

function PipelineBoard({ profile }: { profile: string }) {
  const q = usePipeline(profile);
  return (
    <Pane title={s.system.pipeline} id="pipeline">
      {q.isPending ? <Skeleton lines={4} /> : null}
      {q.error ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}
      {q.data && !q.data.data.available ? <NotAvailable>{q.data.data.note ?? s.system.pipelineEmpty}</NotAvailable> : null}
      {q.data?.data.available ? (
        <div className="flex flex-col gap-[0.25lh]">
          {q.data.data.runs.length === 0 ? <Empty>{s.system.pipelineEmpty}</Empty> : (
            <ul className="m-0 list-none p-0">
              {q.data.data.runs.map((r) => (
                <Run key={r.id} run={r} />
              ))}
            </ul>
          )}
          {q.data.data.breakers.length > 0 ? (
            <div>
              <span className="text-muted">── {s.system.breakers}</span>
              {q.data.data.breakers.map((b) => (
                <div key={b.kind} className="flex flex-wrap gap-x-1">
                  <Tag kind={b.state === "open" ? "fail" : "warn"} label={b.state === "open" ? "OPEN" : "HALF"} />
                  <span>{b.kind}</span>
                  <span className="text-muted">s/d {b.until ? fmtDateTime(b.until) : "-"}</span>
                </div>
              ))}
            </div>
          ) : null}
          {q.data.data.proposal ? (
            <div>
              <span className="text-muted">── {s.system.proposal}</span>{" "}
              <span className="tag tag-warn">[{q.data.data.proposal.label.toUpperCase()}]</span>
              <p className="m-0 text-fg">“{q.data.data.proposal.text}”</p>
              <p className="m-0 text-muted">
                {q.data.data.proposal.run_id} · {fmtDateTime(q.data.data.proposal.at)}
              </p>
            </div>
          ) : null}
        </div>
      ) : null}
    </Pane>
  );
}

export default function SystemView() {
  const { current } = useCurrentProfile();
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <h1 className="m-0 flex items-center gap-1 text-[1em] font-normal text-muted">
        <span className="font-bold text-pri">{s.system.title}</span>
        {current ? (
          <>
            <span aria-hidden="true">›</span> <span className="text-bright">{current}</span>
          </>
        ) : null}
      </h1>
      <div className="grid gap-x-2 gap-y-[0.25lh] lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <Services />
        <Server />
      </div>
      {current ? (
        <>
          <PromotionSummary profile={current} />
          <Jobs profile={current} />
          <div className="grid gap-x-2 gap-y-[0.25lh] lg:grid-cols-2">
            <PipelineBoard profile={current} />
            <LlmPane profile={current} />
          </div>
        </>
      ) : null}
      <Pane title={s.system.logs} id="logs" aside={<span className="tag tag-skip">[U2]</span>}>
        <NotAvailable>{s.system.logsSoon}</NotAvailable>
      </Pane>
    </div>
  );
}
