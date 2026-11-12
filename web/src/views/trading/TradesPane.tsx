import { useMemo, useState } from "react";
import { qk, useBadCursorReset, useTrades } from "../../api/queries";
import type { Trade, TradeState } from "../../api/types";
import { s } from "../../i18n";
import { fmtNum, fmtPrice } from "../../lib/decimal";
import { fmtAgeSeconds, fmtDateTime } from "../../lib/time";
import { Segmented } from "../../ui/FilterInput";
import { Pane } from "../../ui/Pane";
import { Signed } from "../../ui/Signed";
import { Empty, ErrorState, Skeleton } from "../../ui/States";
import { Table, type Column } from "../../ui/Table";
import { LoadMore } from "../../ui/LoadMore";
import { SideText } from "./PositionsPane";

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
    { key: "strategy", label: "strategi", empty: (t) => t.strategy === null, render: (t) => t.strategy ?? <span className="text-muted">-</span> },
  ];
}

interface SelectProps {
  label: string;
  value: string;
  allLabel: string;
  options: readonly string[];
  onChange: (v: string) => void;
}

/** Native select styled as a TUI field: keyboard and touch work everywhere. */
function FilterSelect({ label, value, allLabel, options, onChange }: SelectProps) {
  return (
    <label className="flex items-center gap-1">
      <span className="text-muted">{label}</span>
      <select className="tui-input min-h-[2lh] md:min-h-[1.5lh]" value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">{allLabel}</option>
        {options.map((o) => (
          <option key={o} value={o}>
            {o}
          </option>
        ))}
      </select>
    </label>
  );
}

export function TradesPane({ profile, base, symbols, strategies }: { profile: string; base: string; symbols: readonly string[]; strategies: readonly string[] }) {
  const [state, setState] = useState<TradeState>("closed");
  const [symbol, setSymbol] = useState("");
  const [strategy, setStrategy] = useState("");
  // Server-side exact-match filters (contract 3.7): pagination stays correct.
  const q = useTrades(profile, state, { symbol: symbol || undefined, strategy: strategy || undefined });
  const badCursor = useBadCursorReset(qk.trades(profile, state, symbol || undefined, strategy || undefined), q.error);
  const rows = useMemo(() => q.data?.pages.flatMap((p) => p.items) ?? [], [q.data]);
  const cols = useMemo(() => columns(base), [base]);
  const filtered = symbol !== "" || strategy !== "";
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
        <FilterSelect label="simbol" value={symbol} allLabel={s.trading.allSymbols} options={symbols} onChange={setSymbol} />
        <FilterSelect label="strategi" value={strategy} allLabel={s.trading.allStrategies} options={strategies} onChange={setStrategy} />
        {filtered ? (
          <button
            type="button"
            className="btn"
            onClick={() => {
              setSymbol("");
              setStrategy("");
            }}
          >
            {s.common.clear}
          </button>
        ) : null}
      </div>
      {q.isPending ? <Skeleton lines={5} width={80} /> : null}
      {badCursor ? <p className="m-0 text-info">{s.errors.badCursor}</p> : null}
      {q.error && !q.data && !badCursor ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}
      {q.data && rows.length === 0 ? <Empty>{filtered ? s.trading.tradesFilteredEmpty : s.trading.tradesEmpty}</Empty> : null}
      {rows.length > 0 ? <Table caption={s.trading.trades} columns={cols} rows={rows} rowKey={(t) => t.id} /> : null}
      <LoadMore loaded={rows.length} total={rows.length} hasMore={!!q.hasNextPage} busy={q.isFetchingNextPage} onMore={() => void q.fetchNextPage()} filtered={false} />
    </Pane>
  );
}
