import { useOrders } from "../../api/queries";
import type { Order } from "../../api/types";
import { s } from "../../i18n";
import { fmtNum, fmtPrice } from "../../lib/decimal";
import { fmtClock, fmtDateTime } from "../../lib/time";
import { Pane } from "../../ui/Pane";
import { QueryView } from "../../ui/States";
import { Table, type Column } from "../../ui/Table";
import { SideText } from "./PositionsPane";

const columns: Column<Order>[] = [
  { key: "symbol", label: "simbol", primary: true, render: (o) => o.symbol },
  { key: "role", label: "peran", render: (o) => o.role },
  { key: "side", label: "sisi", render: (o) => <SideText side={o.side} /> },
  { key: "type", label: "tipe", render: (o) => <span className="text-muted">{o.type}</span> },
  { key: "qty", label: "qty", num: true, render: (o) => <span className="text-bright">{fmtNum(o.qty)}</span> },
  { key: "filled", label: "terisi", num: true, empty: (o) => o.filled_qty === null, render: (o) => fmtNum(o.filled_qty) },
  {
    key: "price",
    label: "harga",
    num: true,
    render: (o) => {
      const price = o.trigger_price ?? o.limit_price;
      if (!price) return <span className="text-muted">market</span>;
      return (
        <span>
          <span className="text-muted">{o.trigger_price ? "trg " : "lmt "}</span>
          {fmtPrice(price, o.symbol)}
        </span>
      );
    },
  },
  { key: "status", label: "status", render: (o) => <span className="text-info">{o.status}</span> },
  { key: "origin", label: "asal", render: (o) => <span className="text-muted">{o.origin}{o.reduce_only ? " ·ro" : ""}</span> },
  {
    key: "at",
    label: "dibuat",
    num: true,
    render: (o) => (
      <time dateTime={o.created_at ?? undefined} title={fmtDateTime(o.created_at, true)} className="text-muted">
        {fmtClock(o.created_at)}
      </time>
    ),
  },
];

export function OrdersPane({ profile }: { profile: string }) {
  const q = useOrders(profile, "open");
  return (
    <Pane title={s.trading.orders} id="orders" aside={q.data ? <span>{q.data.items.length}</span> : null}>
      <QueryView query={q} isEmpty={(d) => d.items.length === 0} empty={s.trading.ordersEmpty} lines={2}>
        {(d) => <Table caption={s.trading.orders} columns={columns} rows={d.items} rowKey={(o) => o.id} />}
      </QueryView>
    </Pane>
  );
}
