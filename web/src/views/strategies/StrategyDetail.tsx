import { Fragment } from "react";
import { Link, useSearchParams } from "react-router";
import { ApiError } from "../../api/client";
import { useOverview, useRisk } from "../../api/queries";
import { useCurrentProfile } from "../../app/profile";
import { BacktestPane } from "./BacktestPane";
import { StrategyControl } from "./StrategyControl";
import { useStrategyDecisions, useStrategyDetail, useStrategySignals, useStrategyTrades } from "../../api/queriesU2";
import type { Signal, Trade } from "../../api/types";
import type { StrategyDetail, StrategyRule, StrategySignalRule } from "../../api/typesU2";
import { checkName, fmt, padCheck, s } from "../../i18n";
import { u2 } from "../../i18n/u2";
import { fmtNum, fmtPrice } from "../../lib/decimal";
import { eventSources, overrideRows, scalarParams, type OverrideVerdict } from "../../lib/strategy";
import { fmtClock, fmtDateTime } from "../../lib/time";
import { Markdown } from "../../ui/Markdown";
import { Pane } from "../../ui/Pane";
import { Signed } from "../../ui/Signed";
import { Empty, ErrorState, NotAvailable, QueryView, Skeleton } from "../../ui/States";
import { Table, type Column } from "../../ui/Table";
import { Tag, type TagKind } from "../../ui/Tag";
import { StatusTag, strategyHref } from "./bits";
import { u4s } from "../../i18n/u4strategy";
import { u3 } from "../../i18n/u3";
import { LiveSignificancePane, PauseAdvisory } from "../q1/Significance";

const t = u2.strategies;

function Spec({ d }: { d: StrategyDetail }) {
  const k = t.keys;
  const review = d.review;
  return (
    <Pane title={t.spec} id="spec">
      <dl className="kv m-0 [&_dd]:text-left">
        <dt>{k.version}</dt>
        <dd className="text-bright">{d.version}</dd>
        <dt>{k.status}</dt>
        <dd>
          <StatusTag status={d.status} /> <span className="text-muted">{d.status}</span>
          {d.pinned ? <span className="text-muted"> · {k.pinned}</span> : null}
        </dd>
        {d.description ? (
          <>
            <dt>{k.description}</dt>
            <dd>{d.description}</dd>
          </>
        ) : null}
        <dt>{k.decision_mode}</dt>
        <dd>{d.decision_mode}</dd>
        <dt>{k.timeframe}</dt>
        <dd>{d.timeframe}</dd>
        <dt>{k.schedule}</dt>
        <dd className="text-bright">{d.schedule ?? "-"}</dd>
        <dt>{k.symbols}</dt>
        <dd>{d.symbols.join(", ")}</dd>
        <dt>{k.venues}</dt>
        <dd>{d.venues.join(", ")}</dd>
        <dt>{k.sides}</dt>
        <dd>{d.sides}</dd>
        <dt>{k.leverage}</dt>
        <dd>{d.leverage ? `${fmtNum(d.leverage)}x` : "-"}</dd>
        <dt>{k.created_by}</dt>
        <dd className="text-muted">{d.created_by ?? "-"}</dd>
        <dt>{k.review}</dt>
        <dd>
          {review ? (
            review.matches_file ? (
              <>
                <Tag kind="ok" /> <span className="text-muted">{fmt(t.reviewOk, { at: fmtDateTime(review.reviewed_at) })}</span>
              </>
            ) : (
              <>
                <Tag kind="warn" /> <span className="text-warn">{fmt(t.reviewChanged, { at: fmtDateTime(review.reviewed_at) })}</span>
              </>
            )
          ) : (
            <span className="text-muted">{t.reviewNone}</span>
          )}
        </dd>
        <dt>{k.last_signal}</dt>
        <dd>
          {d.last_signal ? (
            <>
              <span className="text-muted">{fmtDateTime(d.last_signal.at)}</span> {d.last_signal.symbol} {d.last_signal.direction}
              {d.last_signal.decision ? <span className="text-muted"> · {d.last_signal.decision}</span> : null}
            </>
          ) : (
            "-"
          )}
        </dd>
      </dl>
    </Pane>
  );
}

function Params({ rule }: { rule: StrategyRule }) {
  const scalars = scalarParams(rule.params).filter((p) => p.key !== "declared_role");
  return (
    <span className="min-w-0">
      {scalars.map((p, i) => (
        <Fragment key={p.key}>
          {i > 0 ? " " : null}
          <span className="whitespace-nowrap">
            <span className="text-muted">{p.key}=</span>
            <span className={p.text === "-" ? "text-muted" : "text-bright"}>{p.text}</span>
          </span>
        </Fragment>
      ))}
    </span>
  );
}

function SignalRule({ rule }: { rule: StrategySignalRule }) {
  const sources = rule.type === "event" ? eventSources(rule.params) : [];
  const declared = typeof rule.params.declared_role === "string" ? rule.params.declared_role : null;
  return (
    <li className="grid grid-cols-[9ch_minmax(0,1fr)] gap-x-1 border-b border-dashed border-line py-[0.15lh] last:border-0 md:grid-cols-[9ch_14ch_minmax(0,1fr)]">
      <Tag kind={rule.role === "trigger" ? "info" : "skip"} label={t.role[rule.role] ?? rule.role.slice(0, 4).toUpperCase()} />
      <span className="font-bold text-pri">{rule.type}</span>
      <span className="col-span-2 md:col-span-1">
        <Params rule={rule} />
        {declared && declared !== rule.role ? <span className="block text-warn">{fmt(t.declaredRole, { declared })}</span> : null}
        {sources.length > 0 ? (
          <span className="block">
            <span className="text-muted">{t.sources}:</span>
            {sources.map((src, i) => (
              <span key={`${src.channel}-${i}`} className="block pl-[2ch] [overflow-wrap:anywhere]">
                <span className="text-info">{src.channel}</span> <span className="text-muted" title={t.linkText}>{src.url || "-"}</span>
              </span>
            ))}
          </span>
        ) : null}
      </span>
    </li>
  );
}

function Rules({ d }: { d: StrategyDetail }) {
  return (
    <Pane title={t.rules} id="rules" aside={<span>{d.signals.length}</span>}>
      <ul className="m-0 list-none p-0">
        {d.signals.map((r, i) => (
          <SignalRule key={`${r.type}-${i}`} rule={r} />
        ))}
      </ul>
      <dl className="kv m-0 mt-[0.25lh] [&_dd]:text-left">
        <dt>{t.stop}</dt>
        <dd>{d.stop ? <><span className="text-pri">{d.stop.type}</span> <Params rule={d.stop} /></> : <span className="text-warn">-</span>}</dd>
        <dt>{t.sizing}</dt>
        <dd>{d.sizing ? <><span className="text-pri">{d.sizing.type}</span> <Params rule={d.sizing} /></> : "-"}</dd>
      </dl>
    </Pane>
  );
}

const VERDICT_TAG: Record<OverrideVerdict, [TagKind, string]> = {
  tighter: ["ok", t.tighter],
  equal: ["skip", t.equal],
  looser: ["fail", t.looser],
  unknown: ["skip", " ?? "],
};

function Overrides({ profile, d }: { profile: string; d: StrategyDetail }) {
  const risk = useRisk(profile);
  const rows = overrideRows(d.risk_overrides, risk.data?.data.limits);
  return (
    <Pane title={t.overrides} id="overrides" aside={<span>{rows.length}</span>}>
      {rows.length === 0 ? (
        <Empty>{t.overridesNone}</Empty>
      ) : (
        <ul className="m-0 list-none p-0">
          {rows.map((r) => {
            const [kind, label] = VERDICT_TAG[r.verdict];
            return (
              <li key={r.key} className={`grid grid-cols-[8ch_minmax(0,1fr)] gap-x-1 py-[0.1lh] md:grid-cols-[8ch_28ch_minmax(0,1fr)] ${r.verdict === "tighter" ? "bg-bg-2 shadow-[inset_2px_0_0_var(--profit)]" : ""}`}>
                <Tag kind={kind} label={label} />
                <span className="truncate">
                  {r.check ? <span className="text-muted">{padCheck(r.check)} </span> : null}
                  {r.key}
                </span>
                <span className="col-span-2 md:col-span-1">
                  <span className="text-muted">{t.strategyValue} </span>
                  <span className="font-bold text-bright">{fmtNum(r.value)}</span>
                  <span className="text-muted"> · {t.profileValue} </span>
                  <span>{r.profileValue ? fmtNum(r.profileValue) : t.unknownCmp}</span>
                  {r.unit && r.unit !== "count" ? <span className="text-muted"> {r.unit}</span> : null}
                  {r.check && checkName(r.check) ? <span className="text-muted"> · {checkName(r.check)}</span> : null}
                </span>
              </li>
            );
          })}
        </ul>
      )}
      <p className="m-0 mt-[0.25lh] text-muted">{t.overridesNote}</p>
    </Pane>
  );
}

function Playbook({ d }: { d: StrategyDetail }) {
  const pb = d.playbook;
  return (
    <Pane title={t.playbook} id="playbook" aside={<span>{pb.bytes} B</span>}>
      {pb.markdown.trim() ? <Markdown source={pb.markdown} /> : <Empty>{t.playbookEmpty}</Empty>}
      {pb.truncated ? <p className="m-0 text-warn">{fmt(t.playbookTruncated, { shown: new TextEncoder().encode(pb.markdown).length, bytes: pb.bytes })}</p> : null}
      <p className="m-0 mt-[0.25lh] text-muted">{t.playbookNote}</p>
    </Pane>
  );
}

const VERDICT_KIND: Record<string, TagKind> = { good: "ok", bad: "fail", insufficient: "skip" };

function CurationPane({ d }: { d: StrategyDetail }) {
  return (
    <Pane title={t.curation} id="curation">
      {d.curation.length === 0 ? (
        <Empty>{t.curationEmpty}</Empty>
      ) : (
        <ul className="records m-0 list-none p-0">
          {d.curation.map((c) => (
            <li key={c.evaluated_at}>
              <span className="text-muted">{fmtDateTime(c.evaluated_at)}</span> <Tag kind={VERDICT_KIND[c.verdict] ?? "info"} label={t.verdict[c.verdict] ?? c.verdict.slice(0, 4)} />{" "}
              <span>
                {c.status_before ?? "-"} → <span className={c.status_before !== c.status_after ? "font-bold text-bright" : ""}>{c.status_after ?? "-"}</span>
              </span>
              {c.detail ? <span className="block text-muted">{c.detail}</span> : null}
            </li>
          ))}
        </ul>
      )}
    </Pane>
  );
}

const signalCols: Column<Signal>[] = [
  { key: "at", label: "waktu", render: (x) => <span className="text-muted">{fmtDateTime(x.at)}</span> },
  { key: "sym", label: "simbol", primary: true, render: (x) => x.symbol },
  { key: "dir", label: "arah", render: (x) => <span className={x.direction === "long" ? "up" : x.direction === "short" ? "down" : "flat"}>{x.direction}</span> },
  { key: "src", label: "sumber", render: (x) => <span className="text-muted">{x.source}</span> },
  {
    key: "dec",
    label: "keputusan",
    render: (x) =>
      x.decision === "rejected" ? <span className="text-loss">{s.trading.rejected} {x.failed_check ? padCheck(x.failed_check) : ""}</span> : x.decision === "approved" ? <span className="text-profit">{s.trading.approved}</span> : <span className="text-muted">{x.reason ?? "-"}</span>,
  },
];

const tradeCols: Column<Trade>[] = [
  { key: "at", label: "waktu", render: (x) => <span className="text-muted">{fmtDateTime(x.closed_at ?? x.opened_at)}</span> },
  { key: "sym", label: "simbol", primary: true, render: (x) => x.symbol },
  { key: "side", label: "sisi", render: (x) => <span className={x.side === "long" ? "up" : "down"}>{x.side}</span> },
  { key: "entry", label: "entry", num: true, render: (x) => fmtPrice(x.entry_price, x.symbol) },
  { key: "pnl", label: "PnL", num: true, render: (x) => (x.closed_at ? <Signed value={x.realized_pnl} /> : <span className="text-muted">{s.trading.state.open}</span>) },
];

function Recent({ profile, name }: { profile: string; name: string }) {
  const sig = useStrategySignals(profile, name);
  const dec = useStrategyDecisions(profile, name);
  const trd = useStrategyTrades(profile, name);
  return (
    <div className="grid gap-x-2 gap-y-[0.25lh] xl:grid-cols-3">
      <Pane title={t.signalsRecent} id="strat-signals">
        <QueryView query={sig} lines={3} isEmpty={(d) => d.items.length === 0} empty={t.none}>
          {(d) => <Table caption={t.signalsRecent} columns={signalCols} rows={d.items} rowKey={(x) => x.id} />}
        </QueryView>
      </Pane>
      <Pane title={t.decisionsRecent} id="strat-decisions" aside={<Link to={`/trading/${encodeURIComponent(profile)}#decisions`} className="text-pri">{t.openTrading}</Link>}>
        <QueryView query={dec} lines={3} isEmpty={(d) => d.items.length === 0} empty={t.none}>
          {(d) => (
            <ul className="m-0 list-none p-0">
              {d.items.map((x) => (
                <li key={x.id} className="flex flex-wrap gap-x-1">
                  <span className="text-muted">{fmtClock(x.decided_at)}</span>
                  <span className={`tag ${x.outcome === "rejected" ? "tag-fail" : "tag-ok"}`}>{x.outcome === "rejected" ? s.trading.rejected : s.trading.approved}</span>
                  <span>
                    <span className={x.intent.side === "buy" ? "up" : "down"}>{x.intent.side}</span> {fmtNum(x.intent.qty)} {x.intent.symbol}
                  </span>
                  {x.failed_check ? <span className="text-loss">{padCheck(x.failed_check)} {checkName(x.failed_check)}</span> : null}
                </li>
              ))}
            </ul>
          )}
        </QueryView>
      </Pane>
      <Pane title={t.tradesRecent} id="strat-trades">
        <QueryView query={trd} lines={3} isEmpty={(d) => d.items.length === 0} empty={t.none}>
          {(d) => <Table caption={t.tradesRecent} columns={tradeCols} rows={d.items} rowKey={(x) => x.id} />}
        </QueryView>
      </Pane>
    </div>
  );
}

export function StrategyDetailView({ profile, name }: { profile: string; name: string }) {
  const q = useStrategyDetail(profile, name);
  const { pollS } = useCurrentProfile();
  const mode = useOverview(profile, pollS).data?.data.mode ?? null;
  const [search] = useSearchParams();
  const btVersion = Number(search.get("bt")) || null;
  if (q.isPending) return <Skeleton lines={10} width={70} />;
  if (q.error instanceof ApiError && q.error.status === 404) return <NotAvailable>{t.notFound}</NotAvailable>;
  if (q.error || !q.data) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />;
  const d = q.data.data;
  return (
    <>
      <nav aria-label={u4s.editTitle} className="flex flex-wrap gap-x-2">
        <Link to={strategyHref(profile, d.name, "edit")} className="btn btn-sm no-underline">
          {u4s.edit} SKILL.md
        </Link>
        <Link to={strategyHref(profile, d.name, "versi")} className="btn btn-sm no-underline">
          {u4s.versions}
        </Link>
      </nav>
      <PauseAdvisory profile={profile} name={d.name} status={d.status} pauseLabel={u3.strategy.pause} />
      <div className="grid gap-x-2 gap-y-[0.25lh] lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        <Spec d={d} />
        <div className="flex min-w-0 flex-col gap-[0.25lh]">
          <StrategyControl profile={profile} name={d.name} status={d.status} mode={mode} />
          <Rules d={d} />
          <Overrides profile={profile} d={d} />
        </div>
      </div>
      <div className="grid gap-x-2 gap-y-[0.25lh] lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <Playbook d={d} />
        <div className="flex min-w-0 flex-col gap-[0.25lh]">
          <CurationPane d={d} />
        </div>
      </div>
      <LiveSignificancePane profile={profile} name={d.name} />
      <BacktestPane profile={profile} name={d.name} mode={mode} versionId={btVersion} />
      <Recent profile={profile} name={name} />
    </>
  );
}
