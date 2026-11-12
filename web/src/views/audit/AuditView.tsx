import { useMemo, useState } from "react";
import { useSearchParams } from "react-router";
import { Link } from "react-router";
import { useBadCursorReset } from "../../api/queries";
import { qkU2, useAudit } from "../../api/queriesU2";
import type { AuditEvent } from "../../api/typesU2";
import { useCurrentProfile } from "../../app/profile";
import { fmt, s } from "../../i18n";
import { u2 } from "../../i18n/u2";
import { auditText, auditTone, fieldLabel, fieldText, kindLabel, refTarget, wibDay } from "../../lib/audit";
import { fmtClock, fmtDateTime } from "../../lib/time";
import { ExpandList } from "../../ui/ExpandList";
import { Segmented } from "../../ui/FilterInput";
import { LoadMore } from "../../ui/LoadMore";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, NotAvailable, Skeleton } from "../../ui/States";
import { Tag } from "../../ui/Tag";
import { ViewTitle } from "../../ui/ViewTitle";

const t = u2.audit;
const TONE_LABEL: Record<string, string> = { danger: "CRIT", warn: "WARN", ok: " OK ", skip: " ?? ", info: "INFO" };

function Detail({ e }: { e: AuditEvent }) {
  const target = refTarget(e.ref, e.profile, e.fields);
  const entries = Object.entries(e.fields);
  return (
    <>
      <dl className="kv m-0 [&_dd]:text-left">
        <dt>waktu</dt>
        <dd>{fmtDateTime(e.at, true)} WIB</dd>
        <dt>{t.actor.toLowerCase()}</dt>
        <dd className="text-bright">{e.actor}</dd>
        {e.venue ? (
          <>
            <dt>venue</dt>
            <dd>{e.venue}</dd>
          </>
        ) : null}
        {e.symbol ? (
          <>
            <dt>simbol</dt>
            <dd>{e.symbol}</dd>
          </>
        ) : null}
        {entries.map(([k, v]) => (
          <div key={k} className="contents">
            <dt>{fieldLabel(k)}</dt>
            <dd className={k === "failed_check" && v ? "text-loss" : "text-fg"}>{fieldText(v, k)}</dd>
          </div>
        ))}
        <dt>{t.ref}</dt>
        <dd className="text-muted">{e.ref ? `${e.ref.type} ${e.ref.id}` : "-"}</dd>
      </dl>
      <p className="m-0 mt-[0.25lh]">
        {target ? (
          <Link to={target.href} className="text-pri">
            → {fmt(t.open, { target: target.label })}
          </Link>
        ) : (
          <span className="text-muted">· {t.noScreen}</span>
        )}
      </p>
    </>
  );
}

function Head({ e }: { e: AuditEvent }) {
  const tone = auditTone(e);
  return (
    <>
      <time dateTime={e.at} className="text-muted">
        {fmtClock(e.at)}
      </time>
      <span className="whitespace-nowrap max-md:hidden">
        <Tag kind={tone} label={TONE_LABEL[tone]} />
      </span>
      <span className="truncate text-muted max-md:hidden">{kindLabel(e.kind)}</span>
      <span className="min-w-0">
        <span className="md:hidden">
          <Tag kind={tone} label={TONE_LABEL[tone]} />{" "}
        </span>
        <span className={tone === "danger" ? "text-loss" : "text-fg"}>{auditText(e)}</span>
        <span className="text-muted"> · {e.actor}</span>
      </span>
    </>
  );
}

function Feed({ profile }: { profile: string }) {
  const [kind, setKind] = useState("");
  const [actor, setActor] = useState("");
  // ?id=<audit id>: opened from an action's outcome line; that row starts expanded.
  const focus = useSearchParams()[0].get("id");
  const q = useAudit(profile, kind);
  const badCursor = useBadCursorReset(qkU2.audit(profile, kind), q.error);
  const all = useMemo(() => q.data?.pages.flatMap((p) => p.items) ?? [], [q.data]);
  const meta = q.data?.pages[0]?.meta;
  const kinds = meta?.kinds ?? [];
  const actors = useMemo(() => [...new Set(all.map((e) => e.actor))].sort(), [all]);
  const rows = useMemo(() => (actor ? all.filter((e) => e.actor === actor) : all), [all, actor]);
  return (
    <Pane title={t.pane} id="audit" aside={<span>{fmt(s.common.showing, { n: all.length })}</span>}>
      <div className="mb-[0.25lh] flex flex-wrap items-center gap-x-2 gap-y-[0.25lh]">
        <label className="flex items-center gap-1">
          <span className="text-muted">{t.kind}</span>
          <select data-filter className="tui-input max-w-[26ch]" value={kind} onChange={(ev) => setKind(ev.target.value)}>
            <option value="">{t.allKinds}</option>
            {kinds.map((k) => (
              <option key={k} value={k}>
                {kindLabel(k)}
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-1">
          <span className="text-muted">{t.actor}</span>
          <select className="tui-input max-w-[22ch]" value={actor} onChange={(ev) => setActor(ev.target.value)}>
            <option value="">{t.allActors}</option>
            {actors.map((a) => (
              <option key={a} value={a}>
                {a}
              </option>
            ))}
          </select>
        </label>
        {actor ? <span className="text-muted">{t.actorNote}</span> : null}
      </div>
      {meta && meta.state_available === false ? <NotAvailable>{t.stateNa}</NotAvailable> : null}
      {q.isPending ? <Skeleton lines={8} width={70} /> : null}
      {badCursor ? <p className="m-0 text-info">{s.errors.badCursor}</p> : null}
      {q.error && !q.data && !badCursor ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}
      {q.data && all.length === 0 ? <Empty>{t.empty}</Empty> : null}
      {q.data && all.length > 0 && rows.length === 0 ? <Empty>{t.filteredEmpty}</Empty> : null}
      {rows.length > 0 ? (
        <ExpandList
          label={t.pane}
          items={rows}
          itemKey={(e) => e.id}
          initiallyOpen={focus}
          grid="grid-cols-[2ch_8ch_minmax(0,1fr)] md:grid-cols-[2ch_8ch_7ch_17ch_minmax(0,1fr)]"
          before={(e, prev) => (!prev || wibDay(prev.at) !== wibDay(e.at) ? <span>── {fmt(t.day, { day: wibDay(e.at) })}</span> : null)}
          head={(e) => <Head e={e} />}
          detail={(e) => <Detail e={e} />}
        />
      ) : null}
      <LoadMore loaded={rows.length} total={all.length} hasMore={!!q.hasNextPage} busy={q.isFetchingNextPage} onMore={() => void q.fetchNextPage()} filtered={actor.length > 0} />
      <p className="m-0 mt-[0.25lh] text-muted">
        <span aria-hidden="true">※ </span>
        {t.notJournaled}
      </p>
    </Pane>
  );
}

export default function AuditView() {
  const { current, all, select } = useCurrentProfile();
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <ViewTitle
        title={t.title}
        crumbs={current ? [current] : []}
        aside={
          all.length > 1 && current ? (
            <Segmented label={t.profile} value={current} onChange={select} options={all.map((p) => ({ value: p, label: p }))} />
          ) : null
        }
      />
      {current ? <Feed key={current} profile={current} /> : <Empty>{s.overview.noProfiles}</Empty>}
    </div>
  );
}
