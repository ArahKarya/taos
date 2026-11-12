import { usePositions } from "../../api/queries";
import type { Position } from "../../api/types";
import { s } from "../../i18n";
import { fmtNum, fmtPrice } from "../../lib/decimal";
import { fmtAgeSeconds } from "../../lib/time";
import { Pane } from "../../ui/Pane";
import { Signed } from "../../ui/Signed";
import { QueryView } from "../../ui/States";
import { Table, type Column } from "../../ui/Table";
import { Tag } from "../../ui/Tag";

export function SideText({ side }: { side: string }) {
  const up = side === "long" || side === "buy";
  return (
    <span className={up ? "up" : "down"}>
      <span aria-hidden="true">{up ? "▲" : "▼"} </span>
      {side}
    </span>
  );
}

interface Props {
  profile: string;
  base: string;
  selected: string | null;
  onSelect: (symbol: string) => void;
}

export function PositionsPane({ profile, base, selected, onSelect }: Props) {
  const q = usePositions(profile);
  const columns: Column<Position>[] = [
    { key: "symbol", label: "simbol", primary: true, render: (p) => p.symbol },
    { key: "side", label: "sisi", render: (p) => <SideText side={p.side} /> },
    { key: "qty", label: "qty", num: true, render: (p) => <span className="text-bright">{fmtNum(p.qty)}</span> },
    { key: "entry", label: s.trading.entry, num: true, render: (p) => fmtPrice(p.avg_entry, p.symbol) },
    {
      key: "mark",
      label: s.trading.mark,
      num: true,
      render: (p) =>
        p.mark_price ? (
          <span title={`${s.trading.markNote} · ${fmtAgeSeconds(p.mark_age_s)}`}>
            {fmtPrice(p.mark_price, p.symbol)}
            <span className="text-muted"> {fmtAgeSeconds(p.mark_age_s)}</span>
          </span>
        ) : (
          <span className="text-muted" title={s.trading.markNone}>
            -
          </span>
        ),
    },
    { key: "upnl", label: "uPnL", num: true, render: (p) => <Signed value={p.unrealized_pnl} currency={base} /> },
    { key: "stop", label: s.trading.stop, num: true, render: (p) => (p.stop_price ? fmtPrice(p.stop_price, p.symbol) : <span className="text-loss">-</span>) },
    { key: "lev", label: "lev", num: true, empty: (p) => p.leverage === null, render: (p) => (p.leverage ? `${fmtNum(p.leverage)}x` : <span className="text-muted">-</span>) },
    { key: "liq", label: "likuidasi", num: true, empty: (p) => p.liquidation_price === null, render: (p) => (p.liquidation_price ? fmtPrice(p.liquidation_price, p.symbol) : <span className="text-muted">-</span>) },
    { key: "strategy", label: "strategi", empty: (p) => p.strategy === null, render: (p) => p.strategy ?? <span className="text-muted">-</span> },
    {
      key: "protect",
      label: "proteksi",
      render: (p) =>
        p.protected ? (
          <span>
            <Tag kind="ok" /> <span className="text-muted">{p.stop_mode ?? ""}</span>
          </span>
        ) : (
          <span className="tag tag-danger">[{s.trading.unprotected}]</span>
        ),
    },
  ];
  return (
    <Pane title={s.trading.positions} id="positions" aside={q.data ? <span>{q.data.items.length}</span> : null}>
      <QueryView query={q} isEmpty={(d) => d.items.length === 0} empty={s.trading.positionsEmpty} lines={3}>
        {(d) => (
          <Table
            caption={s.trading.positions}
            columns={columns}
            rows={d.items}
            rowKey={(p) => p.id}
            selectedKey={d.items.find((p) => p.symbol === selected)?.id ?? null}
            onSelect={(p) => onSelect(p.symbol)}
            rowClass={(p) => (p.protected ? "" : "text-loss")}
          />
        )}
      </QueryView>
    </Pane>
  );
}
