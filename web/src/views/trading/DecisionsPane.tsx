import { useMemo, useState } from "react";
import { qk, useBadCursorReset, useDecisions } from "../../api/queries";
import type { Decision, Outcome, RiskCheck } from "../../api/types";
import { checkName, fmt, padCheck, s } from "../../i18n";
import { CHECK_CLASS, CHECK_GLYPH, decisionMatches, decisiveCheck, orderedChecks, summarize } from "../../lib/checks";
import { fmtNum, fmtPrice } from "../../lib/decimal";
import { fmtClock, fmtDateTime } from "../../lib/time";
import { FilterInput, Segmented } from "../../ui/FilterInput";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, Skeleton } from "../../ui/States";
import { useListCursor } from "../../ui/useListCursor";

/** 19 cells, one per check in engine order: the whole verdict at a glance. */
export function CheckStrip({ checks }: { checks: readonly RiskCheck[] }) {
  const ordered = orderedChecks(checks);
  const sum = summarize(ordered);
  if (ordered.length === 0) return <span className="text-muted">{"·".repeat(3)} ?</span>;
  return (
    <span role="img" aria-label={fmt(s.trading.checkSummary, { p: sum.passed, f: sum.failed, s: sum.skipped })} className="whitespace-nowrap">
      {ordered.map((c, i) => (
        <span key={`${c.check}-${i}`} className={CHECK_CLASS[c.status]} aria-hidden="true">
          {CHECK_GLYPH[c.status]}
        </span>
      ))}
    </span>
  );
}

function CheckLine({ c, decisive }: { c: RiskCheck; decisive: boolean }) {
  const valueLimit = c.value || c.limit ? `${c.value || "-"}${c.limit ? ` / ${c.limit}` : ""}` : "";
  return (
    <li
      className={`grid grid-cols-[8ch_2ch_minmax(0,1fr)_auto] gap-x-1 md:grid-cols-[8ch_2ch_17ch_minmax(10ch,18ch)_minmax(0,1fr)] ${decisive ? "bg-bg-2 shadow-[inset_2px_0_0_var(--loss)]" : ""}`}
    >
      <span className={c.status === "failed" ? "text-loss font-bold" : "text-fg"}>{padCheck(c.check)}</span>
      <span className={CHECK_CLASS[c.status]}>
        <span aria-hidden="true">{CHECK_GLYPH[c.status]}</span>
        <span className="sr-only">{s.checkStatus[c.status]}</span>
      </span>
      <span className={`truncate ${c.status === "skipped" ? "text-muted" : "text-fg"}`}>{checkName(c.check) || c.check}</span>
      <span className="truncate text-right text-muted md:text-left">{valueLimit}</span>
      <span className={`col-span-2 col-start-3 min-w-0 empty:hidden md:col-span-1 md:col-start-auto ${c.status === "failed" ? "text-loss" : "text-muted"}`}>{c.detail}</span>
    </li>
  );
}

function Detail({ d }: { d: Decision }) {
  const failed = decisiveCheck(d);
  const sum = summarize(d.checks);
  const i = d.intent;
  return (
    <div className="mb-[0.5lh] ml-[2ch] border-l border-line pl-[2ch]">
      {failed ? (
        <p className="m-0 text-loss">
          <span className="font-bold">{s.trading.whyRejected}:</span> {padCheck(failed.check)} {checkName(failed.check)}
          {d.failure_category ? <span className="text-muted"> ({s.trading.category[d.failure_category]})</span> : null}
          {failed.detail ? <span className="text-bright"> · {failed.detail}</span> : null}
        </p>
      ) : null}
      <dl className="kv m-0 [&_dd]:text-left">
        <dt>{s.trading.intent}</dt>
        <dd>
          <span className={i.side === "buy" ? "up" : "down"}>{i.side}</span> <span className="text-bright">{fmtNum(i.qty)}</span> {i.symbol} <span className="text-muted">{i.type}</span>
          {i.limit_price ? <span> @ {fmtPrice(i.limit_price, i.symbol)}</span> : null}
          {i.trigger_price ? <span className="text-muted"> trg {fmtPrice(i.trigger_price, i.symbol)}</span> : null}
          <span className="text-muted"> · stop </span>
          {i.stop_loss ? fmtPrice(i.stop_loss, i.symbol) : <span className="text-warn">-</span>}
          {i.leverage ? <span className="text-muted"> · {fmtNum(i.leverage)}x</span> : null}
          {i.reduce_only ? <span className="text-muted"> · reduce-only</span> : null}
          <span className="text-muted">
            {" "}
            · {i.venue} · {i.origin}
          </span>
        </dd>
        {i.rationale ? (
          <>
            <dt>{s.trading.rationale}</dt>
            <dd className="text-fg">“{i.rationale}”</dd>
          </>
        ) : null}
        <dt>{s.trading.checks}</dt>
        <dd className="text-muted">{fmt(s.trading.checkSummary, { p: sum.passed, f: sum.failed, s: sum.skipped })}</dd>
      </dl>
      {d.checks.length === 0 ? (
        <p className="m-0 mt-[0.25lh] text-muted">{s.trading.noCheckDetails}</p>
      ) : (
        <ol className="m-0 mt-[0.25lh] list-none p-0" aria-label={s.trading.checks}>
          {orderedChecks(d.checks).map((c, i) => (
            <CheckLine key={`${c.check}-${i}`} c={c} decisive={c.check === failed?.check} />
          ))}
        </ol>
      )}
      <p className="m-0 mt-[0.25lh] text-muted">
        {fmtDateTime(d.decided_at, true)} WIB · {s.trading.configHash} {d.config_hash ?? "-"} · {d.order_id ? `${s.trading.orderCreated} ${d.order_id}` : s.trading.noOrder}
      </p>
    </div>
  );
}

function Row({ d, open, onToggle, tabIndex }: { d: Decision; open: boolean; onToggle: () => void; tabIndex: number }) {
  const rejected = d.outcome === "rejected";
  const failed = decisiveCheck(d);
  const detailId = `dec-${d.id}`;
  return (
    <li data-row>
      <button
        type="button"
        tabIndex={tabIndex}
        aria-expanded={open}
        aria-controls={detailId}
        onClick={onToggle}
        className={`focus-inset grid w-full cursor-pointer grid-cols-[2ch_8ch_7ch_minmax(0,1fr)] items-baseline gap-x-1 border-0 bg-transparent p-0 text-left font-[inherit] text-fg hover:bg-bg-2 md:grid-cols-[2ch_8ch_7ch_4ch_minmax(0,1fr)_21ch] ${open ? "bg-bg-2" : ""}`}
      >
        <span className="text-muted" aria-hidden="true">
          {open ? "▾" : "▸"}
        </span>
        <time dateTime={d.decided_at} className="text-muted">
          {fmtClock(d.decided_at)}
        </time>
        <span className={`tag ${rejected ? "tag-fail" : "tag-ok"}`}>{rejected ? s.trading.rejected : s.trading.approved}</span>
        <span className={`max-md:hidden ${rejected ? "text-loss font-bold" : "text-muted"}`}>{failed ? padCheck(failed.check) : "  -"}</span>
        <span className="min-w-0 truncate">
          {failed ? <span className="text-loss md:hidden">{padCheck(failed.check)} </span> : null}
          <span className={d.intent.side === "buy" ? "up" : "down"}>{d.intent.side}</span> <span className="text-bright">{fmtNum(d.intent.qty)}</span> {d.intent.symbol}
          {d.strategy ? <span className="text-muted"> · {d.strategy}</span> : null}
          {failed ? <span className="text-muted max-md:hidden"> · {checkName(failed.check)}</span> : null}
        </span>
        <span className="max-md:col-start-4 max-md:row-start-2">
          <CheckStrip checks={d.checks} />
        </span>
      </button>
      <div id={detailId} hidden={!open}>
        {open ? <Detail d={d} /> : null}
      </div>
    </li>
  );
}

export function DecisionsPane({ profile }: { profile: string }) {
  const [outcome, setOutcome] = useState<Outcome | "all">("all");
  const [filter, setFilter] = useState("");
  const [open, setOpen] = useState<Set<string>>(() => new Set());
  const q = useDecisions(profile, outcome);
  const badCursor = useBadCursorReset(qk.decisions(profile, outcome), q.error);
  const all = useMemo(() => q.data?.pages.flatMap((p) => p.items) ?? [], [q.data]);
  const rows = useMemo(() => all.filter((d) => decisionMatches(d, filter)), [all, filter]);
  const toggle = (id: string) =>
    setOpen((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const cursor = useListCursor(rows.length, (i) => rows[i] && toggle(rows[i].id));

  return (
    <Pane title={s.trading.decisions} id="decisions" aside={<span>Risk Engine</span>}>
      <div className="mb-[0.25lh] flex flex-wrap items-center gap-x-2 gap-y-[0.25lh]">
        <Segmented
          label={s.trading.decisions}
          value={outcome}
          onChange={setOutcome}
          options={[
            { value: "all", label: s.trading.outcome.all },
            { value: "rejected", label: s.trading.outcome.rejected },
            { value: "approved", label: s.trading.outcome.approved },
          ]}
        />
        <FilterInput value={filter} onChange={setFilter} label={`${s.common.filter} ${s.trading.decisions}`} placeholder="simbol / strategi / R9" />
      </div>
      {q.isPending ? <Skeleton lines={6} width={70} /> : null}
      {badCursor ? <p className="m-0 text-info">{s.errors.badCursor}</p> : null}
      {q.error && !q.data && !badCursor ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}
      {q.data && all.length === 0 ? <Empty>{s.trading.decisionsEmpty}</Empty> : null}
      {q.data && all.length > 0 && rows.length === 0 ? <Empty>{s.trading.decisionsFilteredEmpty}</Empty> : null}
      {rows.length > 0 ? (
        <ol className="m-0 list-none p-0" onKeyDown={cursor.onKeyDown} aria-label={s.trading.decisions}>
          {rows.map((d, i) => (
            <Row key={d.id} d={d} open={open.has(d.id)} onToggle={() => {
              cursor.setIndex(i);
              toggle(d.id);
            }} tabIndex={i === cursor.index ? 0 : -1} />
          ))}
        </ol>
      ) : null}
      <LoadMore
        loaded={rows.length}
        total={all.length}
        hasMore={!!q.hasNextPage}
        busy={q.isFetchingNextPage}
        onMore={() => void q.fetchNextPage()}
        filtered={filter.length > 0}
      />
    </Pane>
  );
}

export function LoadMore({ loaded, total, hasMore, busy, onMore, filtered }: { loaded: number; total: number; hasMore: boolean; busy: boolean; onMore: () => void; filtered: boolean }) {
  if (total === 0) return null;
  return (
    <div className="mt-[0.25lh] flex flex-wrap items-center justify-between gap-x-2 border-t border-dashed border-line pt-[0.25lh] text-muted">
      <span>{filtered ? fmt(s.common.showingFiltered, { n: loaded, total }) : fmt(s.common.showing, { n: total })}</span>
      {hasMore ? (
        <button type="button" className="btn" onClick={onMore} disabled={busy}>
          {busy ? `${s.common.loading}…` : `${s.common.loadMore} ↓`}
        </button>
      ) : (
        <span>── {s.common.noMore}</span>
      )}
    </div>
  );
}
