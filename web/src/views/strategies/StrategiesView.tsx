import { lazy } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { useStrategies } from "../../api/queries";
import { useStrategyErrors } from "../../api/queriesU2";
import type { Strategy } from "../../api/types";
import { useCurrentProfile } from "../../app/profile";
import { fmt, s } from "../../i18n";
import { u2 } from "../../i18n/u2";
import { u4s } from "../../i18n/u4strategy";
import { fmtDateTime } from "../../lib/time";
import { Pane } from "../../ui/Pane";
import { Empty, QueryView } from "../../ui/States";
import { Table, type Column } from "../../ui/Table";
import { Tag } from "../../ui/Tag";
import { ViewTitle } from "../../ui/ViewTitle";
import { NEW_STRATEGY, StatusTag, strategyHref } from "./bits";
import { StrategyDetailView } from "./StrategyDetail";
import { AutopilotPane } from "./AutopilotPane";

const t = u2.strategies;

const EditorPage = lazy(() => import("./editor/EditorPage"));
const NewStrategy = lazy(() => import("./editor/NewStrategy"));

function Body({ profile, name, tab }: { profile: string; name: string | undefined; tab: string | undefined }) {
  if (!name) return <List profile={profile} />;
  if (name === NEW_STRATEGY) return <NewStrategy profile={profile} />;
  if (tab === "edit" || tab === "versi") return <EditorPage key={`${profile}/${name}/${tab}`} profile={profile} name={name} tab={tab} />;
  return <StrategyDetailView key={`${profile}/${name}`} profile={profile} name={name} />;
}

function columns(profile: string): Column<Strategy>[] {
  return [
    {
      key: "name",
      label: t.cols.name,
      primary: true,
      render: (x) => (
        <Link to={strategyHref(profile, x.name)} className="text-bright" tabIndex={-1}>
          {x.name}
        </Link>
      ),
    },
    { key: "status", label: t.cols.status, render: (x) => <StatusTag status={x.status} /> },
    { key: "mode", label: t.cols.mode, render: (x) => <span className="text-muted">{x.decision_mode}</span> },
    { key: "tf", label: t.cols.tf, render: (x) => x.timeframe },
    { key: "symbols", label: t.cols.symbols, render: (x) => <span className="whitespace-normal">{x.symbols.join(", ")}</span> },
    { key: "venues", label: t.cols.venues, render: (x) => <span className="text-muted">{x.venues.join(", ")}</span> },
    {
      key: "last",
      label: t.cols.last,
      render: (x) =>
        x.last_signal ? (
          <span>
            <span className="text-muted">{fmtDateTime(x.last_signal.at)}</span> {x.last_signal.symbol} <span className={x.last_signal.direction === "long" ? "up" : x.last_signal.direction === "short" ? "down" : "flat"}>{x.last_signal.direction}</span>
            {x.last_signal.decision ? <span className={x.last_signal.decision === "rejected" ? "text-loss" : "text-profit"}> {x.last_signal.decision === "rejected" ? s.trading.rejected : s.trading.approved}</span> : null}
          </span>
        ) : (
          <span className="text-muted">-</span>
        ),
    },
  ];
}

function LoadErrors({ profile }: { profile: string }) {
  const q = useStrategyErrors(profile);
  const n = q.data?.data.length ?? 0;
  return (
    <Pane title={t.errors} id="load-errors" aside={q.data ? <Tag kind={n > 0 ? "warn" : "ok"} label={n > 0 ? String(n).padStart(4, " ") : undefined} /> : null}>
      <QueryView query={q} lines={2} isEmpty={(d) => d.data.length === 0} empty={t.errorsNone}>
        {(d) => (
          <>
            <p className="m-0 text-warn">{fmt(t.errorsNote, { n: d.data.length })}</p>
            <ul className="records m-0 list-none p-0">
              {d.data.map((e) => (
                <li key={e.folder}>
                  <span className="tag tag-fail">[FAIL]</span> <span className="text-bright">skills/{e.folder}/{e.file}</span>
                  <pre className="m-0 whitespace-pre-wrap font-[inherit] text-loss [overflow-wrap:anywhere]">{e.error}</pre>
                </li>
              ))}
            </ul>
          </>
        )}
      </QueryView>
    </Pane>
  );
}

function List({ profile }: { profile: string }) {
  const q = useStrategies(profile);
  const navigate = useNavigate();
  const loadErrors = q.data?.meta.load_errors ?? 0;
  return (
    <>
      <Pane
        title={t.list}
        id="strategies"
        aside={
          <span className="flex gap-x-2">
            {q.data ? <span>{q.data.items.length}</span> : null}
            <Link to={strategyHref(profile, NEW_STRATEGY)} className="text-pri">
              + {u4s.newStrategy}
            </Link>
          </span>
        }
      >
        <QueryView query={q} lines={4} isEmpty={(d) => d.items.length === 0} empty={t.listEmpty}>
          {(d) => <Table caption={t.list} columns={columns(profile)} rows={d.items} rowKey={(x) => x.name} onSelect={(x) => navigate(strategyHref(profile, x.name))} />}
        </QueryView>
      </Pane>
      {loadErrors > 0 || q.data ? <LoadErrors profile={profile} /> : null}
      <AutopilotPane profile={profile} />
    </>
  );
}

export default function StrategiesView() {
  const { current } = useCurrentProfile();
  const { name, tab } = useParams();
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <ViewTitle
        title={t.title}
        crumbs={[...(current ? [current] : []), ...(name ? [name] : [])]}
        aside={name && current ? <Link to={`/strategi/${encodeURIComponent(current)}`} className="text-pri">{t.back}</Link> : null}
      />
      {!current ? <Empty>{s.overview.noProfiles}</Empty> : <Body profile={current} name={name} tab={tab} />}
    </div>
  );
}
