import { useMemo, useState } from "react";
import { useOverview, usePositions, useRisk, useStrategies } from "../../api/queries";
import { useCurrentProfile } from "../../app/profile";
import { s } from "../../i18n";
import { ModeBadge } from "../../ui/ModeBadge";
import { Empty, ErrorState, Skeleton } from "../../ui/States";
import { CHART_TIMEFRAMES, ChartPane } from "./ChartPane";
import { DecisionsPane } from "./DecisionsPane";
import { OrdersPane } from "./OrdersPane";
import { PositionsPane } from "./PositionsPane";
import { TradesPane } from "./TradesPane";

/**
 * Symbols the chart may ask for: the API only serves candles for allowlisted or strategy
 * symbols (anything else is 400). Ordered: what the daemon quotes (its cache holds those),
 * then open positions, then the rest.
 */
export function chartSymbols(allowed: readonly string[], quotes: readonly string[], positions: readonly string[]): string[] {
  const ok = new Set(allowed);
  return [...new Set([...quotes, ...positions, ...allowed])].filter((sym) => ok.has(sym));
}

function Trading({ profile }: { profile: string }) {
  const { pollS } = useCurrentProfile();
  const ov = useOverview(profile, pollS);
  const positionsQ = usePositions(profile);
  const strategiesQ = useStrategies(profile);
  const positions = useMemo(() => positionsQ.data?.items ?? [], [positionsQ.data]);
  const strategies = useMemo(() => strategiesQ.data?.items ?? [], [strategiesQ.data]);
  const [picked, setPicked] = useState<string | null>(null);
  const [pickedTf, setTimeframe] = useState<string | null>(null);
  const risk = useRisk(profile).data?.data;
  const symbols = useMemo(
    () =>
      chartSymbols(
        [...Object.values(risk?.allowlist ?? {}).flat(), ...strategies.flatMap((st) => st.symbols)],
        ov.data?.data.market_data.quotes.map((q) => q.symbol) ?? [],
        positions.map((p) => p.symbol),
      ),
    [positions, ov.data, strategies, risk],
  );
  const tradeSymbols = useMemo(() => [...new Set([...symbols, ...positions.map((p) => p.symbol)])], [symbols, positions]);
  const symbol = picked ?? symbols[0] ?? null;
  // Default to the timeframe the active strategy trades: that is what the daemon caches.
  const strategyTf = strategies.find((st) => st.status === "active" && (CHART_TIMEFRAMES as readonly string[]).includes(st.timeframe))?.timeframe;
  const timeframe = pickedTf ?? strategyTf ?? "1h";
  const base = ov.data?.data.base_currency ?? "";

  if (ov.isPending) return <Skeleton lines={8} />;
  if (ov.error && !ov.data) return <ErrorState error={ov.error} onRetry={() => void ov.refetch()} />;

  return (
    <div className="flex flex-col gap-[0.25lh]">
      <h1 className="m-0 flex items-center gap-1 text-[1em] font-normal text-muted">
        <span className="text-pri font-bold">{s.trading.title}</span> <span aria-hidden="true">›</span> <span className="text-bright">{profile}</span>{" "}
        <ModeBadge mode={ov.data?.data.mode} />
      </h1>
      <PositionsPane profile={profile} base={base} selected={symbol} onSelect={setPicked} />
      <OrdersPane profile={profile} />
      <div className="grid gap-x-2 gap-y-[0.25lh] xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        <ChartPane
          profile={profile}
          symbols={symbols}
          symbol={symbol}
          onSymbol={setPicked}
          timeframe={timeframe}
          onTimeframe={setTimeframe}
          position={positions.find((p) => p.symbol === symbol)}
          daemonRunning={ov.data?.data.daemon.running ?? false}
        />
        <DecisionsPane profile={profile} />
      </div>
      <TradesPane profile={profile} base={base} symbols={tradeSymbols} strategies={strategies.map((st) => st.name)} />
    </div>
  );
}

export default function TradingView() {
  const { current } = useCurrentProfile();
  if (!current) return <Empty>{s.overview.noProfiles}</Empty>;
  return <Trading key={current} profile={current} />;
}
