import { useState } from "react";
import { useRegime } from "../../api/queriesReview";
import { REGIME_TIMEFRAMES } from "../../api/endpointsReview";
import type { Regime, RegimeRow } from "../../api/typesReview";
import { useCurrentProfile } from "../../app/profile";
import { fmt } from "../../i18n";
import { rev } from "../../i18n/review";
import { fmtNum } from "../../lib/decimal";
import { effectiveSides, sidesText } from "../../lib/review";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, Skeleton } from "../../ui/States";
import { ViewTitle } from "../../ui/ViewTitle";

const DEFAULT_TF = "1h";

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div className="reg-metric">
      <dt className="text-muted">{label}</dt>
      <dd className="m-0 text-bright">{value}</dd>
    </div>
  );
}

const short = (value: string | null, dp: number): string => (value === null ? "-" : Number(value).toFixed(dp));

function SymbolCard({ row, shortCapable }: { row: RegimeRow; shortCapable: boolean }) {
  const sides = effectiveSides(row.allowed, shortCapable);
  return (
    <article className="reg-card" data-testid="reg-symbol" data-blocked={sides.length === 0 ? "true" : "false"} aria-label={row.symbol}>
      <header className="reg-head">
        <h3 className="m-0 text-[1em] text-bright">{row.symbol}</h3>
        <span className="text-muted">{fmtNum(row.close)}</span>
      </header>
      <p className={`m-0 font-bold ${sides.length ? "up" : "text-warn"}`} data-testid="reg-sides">
        <span className="text-muted font-normal">{rev.allowed}: </span>
        {sidesText(sides)}
      </p>
      {row.ok ? (
        <>
          <dl className="reg-metrics m-0">
            <Metric label={rev.trend} value={rev.trendLabel[row.trend ?? ""] ?? "-"} />
            <Metric label={rev.structure} value={rev.structLabel[row.structure ?? ""] ?? "-"} />
            <Metric label="RSI" value={short(row.rsi, 1)} />
            <Metric label="ATR" value={`${short(row.atr, 4)} (${short(row.atr_pct, 2)}%)`} />
            <Metric label={rev.atrRank} value={row.atr_rank === null ? "-" : `${short(row.atr_rank, 0)}%`} />
            <Metric label="ER" value={short(row.er, 2)} />
          </dl>
          <p className="m-0 text-muted [overflow-wrap:anywhere]" data-testid="reg-rationale">
            {row.rationale ?? "-"}
          </p>
        </>
      ) : (
        <p className="m-0 text-muted">{rev.noData}</p>
      )}
    </article>
  );
}

function Reading({ data }: { data: Regime }) {
  const spec = data.spec;
  return (
    <>
      <Pane title={rev.rule} id="reg-rule">
        <p className="m-0 text-muted">
          {fmt(rev.ruleText, { ema: spec.trend_ema, atr: spec.atr_period, look: spec.vol_lookback, er: spec.er_period, min: spec.er_min, rsi: spec.rsi_period })}
        </p>
        <p className="m-0 text-muted">{rev.ruleNote}</p>
        {data.short_capable ? null : (
          <p className="m-0 text-warn" data-testid="reg-spot-note">
            {rev.spotNote}
          </p>
        )}
      </Pane>
      {data.symbols.length === 0 ? (
        <Empty>{rev.emptyRegime}</Empty>
      ) : (
        <div className="reg-grid">
          {data.symbols.map((row) => (
            <SymbolCard key={row.symbol} row={row} shortCapable={data.short_capable} />
          ))}
        </div>
      )}
    </>
  );
}

function Regimes({ profile }: { profile: string }) {
  const [timeframe, setTimeframe] = useState(DEFAULT_TF);
  const query = useRegime(profile, timeframe);
  const data = query.data?.data;
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <ViewTitle
        title={rev.titleRegime}
        crumbs={[profile]}
        aside={
          <span className="inline-flex flex-wrap items-center gap-x-1" role="group" aria-label={rev.tf}>
            {REGIME_TIMEFRAMES.map((tf) => (
              <button key={tf} type="button" className="term-tab" aria-pressed={tf === timeframe} onClick={() => setTimeframe(tf)}>
                {tf}
              </button>
            ))}
          </span>
        }
      />
      {query.isPending ? <Skeleton lines={6} /> : null}
      {query.error ? <ErrorState error={query.error} onRetry={() => void query.refetch()} /> : null}
      {data ? <Reading data={data} /> : null}
      <p className="m-0 text-muted">{rev.readOnly}</p>
    </div>
  );
}

/** REG: current regime reading of every allowlisted symbol. Read-only; the daemon does the reading. */
export default function RegimeView() {
  const { current } = useCurrentProfile();
  if (!current) return <ViewTitle title={rev.titleRegime} />;
  return <Regimes key={current} profile={current} />;
}
