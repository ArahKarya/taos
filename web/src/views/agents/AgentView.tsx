import { useMemo, useState } from "react";
import { useSearchParams } from "react-router";
import { ApiError } from "../../api/client";
import { useBadCursorReset, useOverview } from "../../api/queries";
import { ChatPane } from "./ChatPane";
import { ProposalsPane } from "./ProposalsPane";
import { qkU2, useAgentMemory, useAgentSessions } from "../../api/queriesU2";
import type { AgentSession, MemoryBlock } from "../../api/typesU2";
import { useCurrentProfile } from "../../app/profile";
import { fmt, s } from "../../i18n";
import { u2 } from "../../i18n/u2";
import { spanSeconds } from "../../lib/countdown";
import { fmtUsdSmall } from "../../lib/decimal";
import { fmtAgeSeconds, fmtClock, fmtDateTime } from "../../lib/time";
import { ExpandList } from "../../ui/ExpandList";
import { Segmented } from "../../ui/FilterInput";
import { LoadMore } from "../../ui/LoadMore";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, NotAvailable, QueryView, Skeleton } from "../../ui/States";
import { Tag, type TagKind } from "../../ui/Tag";
import { ViewTitle } from "../../ui/ViewTitle";

const t = u2.agents;
const ORIGINS = ["", "operator", "scheduler", "gateway", "webhook", "subagent"] as const;
const STATUS_TAG: Record<string, TagKind> = { active: "info", ended: "ok", interrupted: "warn" };

export interface SessionRow {
  s: AgentSession;
  depth: number;
  children: number;
}

/**
 * Delegation tree within the loaded sessions: a sub-agent sits under its parent when the parent
 * is loaded too; otherwise it stays at the top level and says which parent it came from.
 */
export function sessionTree(sessions: readonly AgentSession[]): SessionRow[] {
  const ids = new Set(sessions.map((x) => x.id));
  const kids = new Map<string, AgentSession[]>();
  for (const x of sessions) {
    if (x.parent_id && ids.has(x.parent_id) && x.parent_id !== x.id) kids.set(x.parent_id, [...(kids.get(x.parent_id) ?? []), x]);
  }
  const out: SessionRow[] = [];
  const seen = new Set<string>();
  const walk = (x: AgentSession, depth: number) => {
    if (seen.has(x.id)) return;
    seen.add(x.id);
    const children = kids.get(x.id) ?? [];
    out.push({ s: x, depth, children: children.length });
    for (const c of children) walk(c, depth + 1);
  };
  for (const x of sessions) if (!x.parent_id || !ids.has(x.parent_id)) walk(x, 0);
  for (const x of sessions) walk(x, 0);
  return out;
}

function toolText(calls: Record<string, number>): string {
  const parts = Object.entries(calls).map(([k, v]) => `${t.toolStatus[k] ?? k} ${v}`);
  return parts.length ? parts.join(" · ") : "0";
}

function Head({ r }: { r: SessionRow }) {
  const x = r.s;
  const failed = x.tool_calls.failed ?? 0;
  return (
    <>
      <time dateTime={x.started_at} className="text-muted">
        {fmtClock(x.started_at)}
      </time>
      <Tag kind={STATUS_TAG[x.status] ?? "info"} label={t.status[x.status] ?? x.status.slice(0, 4).toUpperCase()} title={t.statusWord[x.status] ?? x.status} />
      <span className="min-w-0 truncate">
        {r.depth > 0 ? <span className="tree-prefix" aria-hidden="true">{"   ".repeat(r.depth - 1)}└─ </span> : null}
        <span className="text-bright">{t.origins[x.origin] ?? x.origin}</span>
        {x.strategy ? <span className="text-muted"> · {x.strategy}</span> : null}
        <span className="text-muted"> · {x.model ?? "-"}</span>
        {r.children > 0 ? <span className="text-info"> · {fmt(t.children, { n: r.children })}</span> : null}
        {failed > 0 ? <span className="text-loss"> · ✗{failed}</span> : null}
      </span>
      <span className="whitespace-nowrap text-right max-md:hidden">{fmtUsdSmall(x.cost_usd)} USD</span>
    </>
  );
}

function Detail({ x }: { x: AgentSession }) {
  const k = t.keys;
  const dur = spanSeconds(x.started_at, x.ended_at);
  return (
    <dl className="kv m-0 [&_dd]:text-left">
      <dt>{k.id}</dt>
      <dd className="text-bright">{x.id}</dd>
      {x.parent_id ? (
        <>
          <dt>↑</dt>
          <dd>{fmt(t.delegatedFrom, { id: x.parent_id })}</dd>
        </>
      ) : null}
      <dt>{k.model}</dt>
      <dd>{x.model ?? "-"}</dd>
      <dt>{k.strategy}</dt>
      <dd>{x.strategy ?? "-"}</dd>
      <dt>{k.started}</dt>
      <dd>{fmtDateTime(x.started_at, true)} WIB</dd>
      <dt>{k.ended}</dt>
      <dd>{x.ended_at ? `${fmtDateTime(x.ended_at, true)} WIB` : <span className="text-info">{t.running}</span>}</dd>
      <dt>{k.duration}</dt>
      <dd>{dur !== null ? fmtAgeSeconds(dur) : "-"}</dd>
      <dt>{k.tokens}</dt>
      <dd>
        {x.input_tokens.toLocaleString("en-US")} / {x.output_tokens.toLocaleString("en-US")}
      </dd>
      <dt>{k.cost}</dt>
      <dd className="text-bright">{fmtUsdSmall(x.cost_usd)} USD</dd>
      <dt>{k.messages}</dt>
      <dd>{x.messages}</dd>
      <dt>{k.tools}</dt>
      <dd className={(x.tool_calls.failed ?? 0) > 0 ? "text-loss" : ""}>{toolText(x.tool_calls)}</dd>
    </dl>
  );
}

function Sessions({ profile }: { profile: string }) {
  const [origin, setOrigin] = useState<string>("");
  const [params] = useSearchParams();
  const focus = params.get("sesi");
  const q = useAgentSessions(profile, origin);
  const badCursor = useBadCursorReset(qkU2.sessions(profile, origin), q.error);
  const all = useMemo(() => q.data?.pages.flatMap((p) => p.items) ?? [], [q.data]);
  const rows = useMemo(() => sessionTree(all), [all]);
  const na = q.error instanceof ApiError && q.error.status === 503;
  return (
    <Pane title={t.sessions} id="sessions" aside={q.data ? <span>{all.length}</span> : null}>
      <div className="mb-[0.25lh]">
        <Segmented label={t.origin} value={origin} onChange={setOrigin} options={ORIGINS.map((o) => ({ value: o, label: t.origins[o] ?? o }))} />
      </div>
      {q.isPending ? <Skeleton lines={6} width={70} /> : null}
      {na ? <NotAvailable>{t.sessionsNa}</NotAvailable> : null}
      {badCursor ? <p className="m-0 text-info">{s.errors.badCursor}</p> : null}
      {q.error && !q.data && !na && !badCursor ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}
      {q.data && all.length === 0 ? <Empty>{t.sessionsEmpty}</Empty> : null}
      {rows.length > 0 ? (
        <ExpandList
          label={t.sessions}
          items={rows}
          itemKey={(r) => r.s.id}
          initiallyOpen={focus}
          grid="grid-cols-[2ch_8ch_6ch_minmax(0,1fr)] md:grid-cols-[2ch_8ch_6ch_minmax(0,1fr)_14ch]"
          head={(r) => <Head r={r} />}
          detail={(r) => <Detail x={r.s} />}
        />
      ) : null}
      <LoadMore loaded={all.length} total={all.length} hasMore={!!q.hasNextPage} busy={q.isFetchingNextPage} onMore={() => void q.fetchNextPage()} filtered={false} />
      <p className="m-0 mt-[0.25lh] text-muted">
        <span aria-hidden="true">※ </span>
        {t.metaOnly}
      </p>
    </Pane>
  );
}

function Block({ title, b }: { title: string; b: MemoryBlock }) {
  return (
    <div>
      <div className="text-muted">
        ── {title} {b.updated_at ? `· ${fmt(t.updated, { at: fmtDateTime(b.updated_at) })}` : ""}
      </div>
      {b.entries.length === 0 ? (
        <Empty>{t.entriesEmpty}</Empty>
      ) : (
        <ul className="m-0 list-none p-0">
          {b.entries.map((e, i) => (
            <li key={i} className="[overflow-wrap:anywhere]">
              <span className="text-muted" aria-hidden="true">
                ·{" "}
              </span>
              {e}
            </li>
          ))}
        </ul>
      )}
      {b.truncated ? <p className="m-0 text-warn">{t.truncated}</p> : null}
    </div>
  );
}

function Memory({ profile }: { profile: string }) {
  const q = useAgentMemory(profile);
  return (
    <Pane title={t.memory} id="memory">
      <QueryView query={q} lines={5}>
        {({ data }) => (
          <div className="flex flex-col gap-[0.5lh]">
            <Block title={t.notes} b={data.agent_notes} />
            <Block title={t.profile} b={data.operator_profile} />
            {data.proposals.pending > 0 ? (
              <p className="m-0">
                <span className="tag tag-warn">[WARN]</span> {fmt(t.pending, { n: data.proposals.pending })}
              </p>
            ) : null}
            <p className="m-0 text-muted">
              {data.last_review ? fmt(t.review, { at: fmtDateTime(data.last_review.at), trades: data.last_review.trades, status: data.last_review.status }) : t.reviewNone}
              {data.last_review?.detail ? ` · ${data.last_review.detail}` : ""}
            </p>
          </div>
        )}
      </QueryView>
    </Pane>
  );
}

export default function AgentView() {
  const { current, pollS } = useCurrentProfile();
  const mode = useOverview(current, pollS).data?.data.mode ?? null;
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <ViewTitle title={t.title} crumbs={current ? [current] : []} />
      {current ? (
        <div className="grid gap-x-2 gap-y-[0.25lh] lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
          <div className="flex min-w-0 flex-col gap-[0.25lh]">
            <ChatPane profile={current} mode={mode} />
            <Sessions profile={current} />
          </div>
          <div className="flex min-w-0 flex-col gap-[0.25lh]">
            <ProposalsPane profile={current} mode={mode} />
            <Memory profile={current} />
          </div>
        </div>
      ) : (
        <Empty>{s.overview.noProfiles}</Empty>
      )}
    </div>
  );
}
