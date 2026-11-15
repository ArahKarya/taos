import { useDataCoverage } from "../../api/queriesData";
import type { DataSeries, DataTotals } from "../../api/typesData";
import { useCurrentProfile } from "../../app/profile";
import { dat } from "../../i18n/data";
import { fmtBytes, fmtCount } from "../../lib/data";
import { fmtAge, fmtDateTime } from "../../lib/time";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, Skeleton } from "../../ui/States";
import { Table, type Column } from "../../ui/Table";
import { ViewTitle } from "../../ui/ViewTitle";

const COLUMNS: readonly Column<DataSeries>[] = [
  {
    key: "symbol",
    label: dat.colSymbol,
    primary: true,
    render: (r) => (
      <span data-testid="data-row">
        <span className="text-bright">{r.symbol}</span> <span className="text-muted">{r.source}</span>
      </span>
    ),
  },
  { key: "tf", label: dat.colTf, render: (r) => r.timeframe },
  { key: "from", label: dat.colFrom, empty: (r) => r.from === null, render: (r) => <span className="text-muted">{fmtDateTime(r.from).slice(0, 10)}</span> },
  { key: "to", label: dat.colTo, empty: (r) => r.to === null, render: (r) => <span className="text-muted">{fmtDateTime(r.to)}</span> },
  {
    key: "candles",
    label: dat.colCandles,
    num: true,
    render: (r) => (r.candles === 0 ? <span className="text-muted">{dat.noData}</span> : fmtCount(r.candles)),
  },
  {
    key: "missing",
    label: dat.colMissing,
    num: true,
    empty: (r) => r.candles === 0,
    render: (r) => <span className={r.missing > 0 ? "down" : "text-muted"}>{fmtCount(r.missing)}</span>,
  },
  {
    key: "gaps",
    label: dat.colGaps,
    num: true,
    empty: (r) => r.candles === 0,
    render: (r) => <span className={r.gaps > 0 ? "down" : "text-muted"}>{fmtCount(r.gaps)}</span>,
  },
  { key: "size", label: dat.colSize, num: true, empty: (r) => r.candles === 0, render: (r) => fmtBytes(r.bytes) },
  { key: "updated", label: dat.colUpdated, num: true, empty: (r) => r.updated_at === null, render: (r) => <span className="text-muted">{fmtAge(r.updated_at)}</span> },
];

function Row({ label, testId, children }: { label: string; testId: string; children: React.ReactNode }) {
  return (
    <div className="term-row" data-testid={testId}>
      <dt className="text-muted">{label}</dt>
      <dd className="m-0 min-w-0 text-right">{children}</dd>
    </div>
  );
}

function SummaryPane({ totals }: { totals: DataTotals }) {
  return (
    <Pane title={dat.summary} id="data-summary" className="mon-s2" aside={<span>{dat.summaryAside}</span>}>
      <dl className="term-rows m-0">
        <Row label={dat.rowSeries} testId="data-series">
          <span className="text-bright">{fmtCount(totals.series)}</span>
        </Row>
        <Row label={dat.rowCandles} testId="data-candles">
          <span className="text-bright">{fmtCount(totals.candles)}</span>
        </Row>
        <Row label={dat.rowMissing} testId="data-missing">
          <span className={totals.missing > 0 ? "down" : "text-muted"}>{fmtCount(totals.missing)}</span>
        </Row>
        <Row label={dat.rowSize} testId="data-size">
          <span className="text-bright">{fmtBytes(totals.bytes)}</span>
        </Row>
      </dl>
    </Pane>
  );
}

function Data({ profile }: { profile: string }) {
  const query = useDataCoverage(profile);
  const cov = query.data?.data;
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <ViewTitle title={dat.title} crumbs={[profile]} />
      {query.isPending ? <Skeleton lines={6} /> : null}
      {query.error ? <ErrorState error={query.error} onRetry={() => void query.refetch()} /> : null}
      {cov && !cov.root_ready ? <Empty>{dat.notReady}</Empty> : null}
      {cov && cov.root_ready && cov.series.length === 0 ? <Empty>{dat.empty}</Empty> : null}
      {cov && cov.root_ready && cov.series.length > 0 ? (
        <div className="mon-grid">
          <SummaryPane totals={cov.totals} />
          <Pane title={dat.series} id="data-series-pane" className="mon-s4" aside={<span>{cov.series.length}</span>}>
            <div className="term-scroll">
              <Table caption={dat.series} columns={COLUMNS} rows={cov.series} rowKey={(r) => `${r.source}/${r.symbol}/${r.timeframe}`} />
            </div>
          </Pane>
        </div>
      ) : null}
      <p className="m-0 text-muted" data-testid="data-readonly">
        {dat.readOnly}
      </p>
    </div>
  );
}

/** DATA: coverage of the local market datasheet. Read-only; never offers an action. */
export default function DataView() {
  const { current } = useCurrentProfile();
  if (!current) return <ViewTitle title={dat.title} />;
  return <Data key={current} profile={current} />;
}
