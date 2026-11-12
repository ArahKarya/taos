import { lazy, Suspense } from "react";
import { ApiError } from "../../api/client";
import { useCandles } from "../../api/queries";
import type { Position } from "../../api/types";
import { fmt, s } from "../../i18n";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, NotAvailable, Skeleton } from "../../ui/States";

const CandleChart = lazy(() => import("./CandleChart"));

export const CHART_TIMEFRAMES = ["5m", "15m", "1h", "4h", "1d"] as const;

interface Props {
  profile: string;
  symbols: readonly string[];
  symbol: string | null;
  onSymbol: (s: string) => void;
  timeframe: string;
  onTimeframe: (tf: string) => void;
  position: Position | undefined;
}

function Picker({ label, values, value, onChange }: { label: string; values: readonly string[]; value: string | null; onChange: (v: string) => void }) {
  return (
    <div role="radiogroup" aria-label={label} className="flex flex-wrap items-center">
      <span className="mr-1 text-muted">{label}</span>
      {values.map((v) => {
        const on = v === value;
        return (
          <button
            key={v}
            type="button"
            role="radio"
            aria-checked={on}
            onClick={() => onChange(v)}
            className={`min-h-[2lh] cursor-pointer border-0 px-1 font-[inherit] md:min-h-[1.5lh] ${on ? "bg-pri font-bold text-[var(--pri-ink)]" : "bg-transparent text-muted hover:text-fg"}`}
          >
            {v}
          </button>
        );
      })}
    </div>
  );
}

export function ChartPane({ profile, symbols, symbol, onSymbol, timeframe, onTimeframe, position }: Props) {
  const q = useCandles(profile, symbol, timeframe);
  const daemonDown = q.error instanceof ApiError && q.error.status === 503;
  return (
    <Pane title={s.trading.chart} id="chart" aside={<span className="max-sm:hidden">{s.trading.markersHelp}</span>}>
      <div className="mb-[0.25lh] flex flex-wrap gap-x-3">
        <Picker label={s.trading.symbol} values={symbols} value={symbol} onChange={onSymbol} />
        <Picker label={s.trading.timeframe} values={CHART_TIMEFRAMES} value={timeframe} onChange={onTimeframe} />
      </div>
      {!symbol ? <Empty>{s.trading.chartNoSymbol}</Empty> : null}
      {symbol && q.isPending ? <Skeleton lines={8} width={70} /> : null}
      {daemonDown ? <NotAvailable>{s.trading.chartDown}</NotAvailable> : null}
      {q.error && !daemonDown ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}
      {q.data && q.data.data.candles.length === 0 ? <Empty>{fmt(s.trading.chartEmpty, { symbol: symbol ?? "", tf: timeframe })}</Empty> : null}
      {q.data && q.data.data.candles.length > 0 ? (
        <Suspense fallback={<Skeleton lines={8} width={70} />}>
          <CandleChart series={q.data.data} position={position} />
        </Suspense>
      ) : null}
      <p className="m-0 mt-[0.25lh] text-muted">
        TradingView Lightweight Charts™ · Copyright (c) TradingView, Inc. ·{" "}
        <a href="https://www.tradingview.com/" rel="noreferrer noopener" target="_blank" className="text-muted">
          tradingview.com
        </a>
      </p>
    </Pane>
  );
}
