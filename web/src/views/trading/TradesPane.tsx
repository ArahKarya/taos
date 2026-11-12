import { useMemo, useState } from "react";
import { useTrades } from "../../api/queries";
import type { Trade, TradeState } from "../../api/types";
import { s } from "../../i18n";
import { fmtNum, fmtPrice } from "../../lib/decimal";
import { fmtAgeSeconds, fmtDateTime } from "../../lib/time";
import { FilterInput, Segmented } from "../../ui/FilterInput";
import { Pane } from "../../ui/Pane";
import { Signed } from "../../ui/Signed";
import { Empty, ErrorState, Skeleton } from "../../ui/States";
import { Table, type Column } from "../../ui/Table";
import { LoadMore } from "./DecisionsPane";
import { SideText } from "./PositionsPane";

export function tradeMatches(t: Trade, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  const hay = `${t.symbol} ${t.venue} ${t.strategy ?? ""} ${t.side}`.toLowerCase();
  return q.split(/\s+/).every((part) => hay.includes(part));
}

function duration(t: Trade): string {
  if (!t.opened_at || !t.closed_at) return "-";
  return fmtAgeSeconds((Date.parse(t.closed_at) - Date.parse(t.opened_at)) / 1000);
}

function columns(base: string): Column<Trade>[] {
  return [
    { key: "closed", label: "ditutup", render: (t) => <span className="text-muted">{t.closed_at ? fmtDateTime(t.closed_at) : s.trading.state.open}</span> },
    { key: "symbol", label: "simbol", primary: true, render: (t) => t.symbol },
    { key: "side", label: "sisi", render: (t) => <SideText side={t.side} /> },
    { key: "qty", label: "qty", num: true, render: (t) => fmtNum(t.qty) },
    { key: "entry", label: s.trading.entry, num: true, render: (t) => fmtPrice(t.entry_price, t.symbol) },
    { key: "exit", label: s.trading.exit, num: true, render: (t) => fmtPrice(t.exit_price, t.symbol) },
    { key: "pnl", label: "PnL", num: true, render: (t) => <Signed value={t.realized_pnl} currency={base} /> },
    {
      key: "fees",
      label: s.trading.fees,
      num: true,
      render: (t) => (t.fees.length ? <span className="text-muted">{t.fees.map((f) => `${fmtNum(f.amount)} ${f.asset}`).join(" + ")}</span> : <span className="text-muted">-</span>),
    },
    { key: "dur", label: "durasi", num: true, render: (t) => <span className="text-muted">{duration(t)}</span> },
    { key: "strategy", label: "strategi", render: (t) => t.strategy ?? <span className="text-muted">-</span> },
  ];
}

export function TradesPane({ profile, base }: { profile: string; base: string }) {
  const [state, setState] = useState<TradeState>("closed");
  const [filter, setFilter] = useState("");
  const q = useTrades(profile, state);
  const all = useMemo(() => q.data?.pages.flatMap((p) => p.items) ?? [], [q.data]);
  const rows = useMemo(() => all.filter((t) => tradeMatches(t, filter)), [all, filter]);
  const cols = useMemo(() => columns(base), [base]);
  return (
    <Pane title={s.trading.trades} id="trades">
      <div className="mb-[0.25lh] flex flex-wrap items-center gap-x-2 gap-y-[0.25lh]">
        <Segmented
          label={s.trading.trades}
          value={state}
          onChange={setState}
          options={[
            { value: "closed", label: s.trading.state.closed },
            { value: "open", label: s.trading.state.open },
            { value: "all", label: s.trading.state.all },
          ]}
        />
        <FilterInput value={filter} onChange={setFilter} label={`${s.common.filter} ${s.trading.trades}`} />
      </div>
      {q.isPending ? <Skeleton lines={5} width={80} /> : null}
      {q.error && !q.data ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}
      {q.data && all.length === 0 ? <Empty>{s.trading.tradesEmpty}</Empty> : null}
      {q.data && all.length > 0 && rows.length === 0 ? <Empty>{s.trading.tradesFilteredEmpty}</Empty> : null}
      {rows.length > 0 ? <Table caption={s.trading.trades} columns={cols} rows={rows} rowKey={(t) => t.id} /> : null}
      <LoadMore loaded={rows.length} total={all.length} hasMore={!!q.hasNextPage} busy={q.isFetchingNextPage} onMore={() => void q.fetchNextPage()} filtered={filter.length > 0} />
    </Pane>
  );
}
