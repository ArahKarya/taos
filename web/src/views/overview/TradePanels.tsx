import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api } from "../../api/endpoints";
import { qk, useOrders, usePositions } from "../../api/queries";
import type { Decision, Overview } from "../../api/types";
import type { PanelDef } from "../../app/terminal";
import { s } from "../../i18n";
import { term } from "../../i18n/term";
import { fmtNum, fmtPrice } from "../../lib/decimal";
import { fmtClock, fmtDateTime } from "../../lib/time";
import { Signed } from "../../ui/Signed";
import { Empty, ErrorState, Skeleton } from "../../ui/States";
import { Row, TermPanel } from "./TermPanel";

const LINES = 3;
const DECISIONS = 8;
/** Same refresh as the other journal tables. */
const REFRESH_MS = 15_000;

const tradingHref = (profile: string) => `/trading/${encodeURIComponent(profile)}`;

function Positions({ profile }: { profile: string }) {
  const items = usePositions(profile).data?.items ?? [];
  return (
    <>
      {items.slice(0, LINES).map((p) => (
        <li key={p.id} className="flex min-w-0 flex-wrap gap-x-1" data-testid="order-position">
          <span className={p.side === "long" ? "up" : "down"}>{p.side}</span>
          <span className="text-bright">{fmtNum(p.qty)}</span>
          <span>{p.symbol}</span>
          <span className="text-muted">@ {fmtPrice(p.avg_entry, p.symbol)}</span>
          <Signed value={p.unrealized_pnl} glyph={false} />
        </li>
      ))}
    </>
  );
}

function Orders({ profile }: { profile: string }) {
  const items = useOrders(profile, "open").data?.items ?? [];
  return (
    <>
      {items.slice(0, LINES).map((o) => (
        <li key={o.id} className="flex min-w-0 flex-wrap gap-x-1" data-testid="order-open">
          <span className={o.side === "buy" ? "up" : "down"}>{o.side}</span>
          <span className="text-bright">{fmtNum(o.qty)}</span>
          <span>{o.symbol}</span>
          <span className="text-muted">
            {o.type} {o.role}
          </span>
        </li>
      ))}
    </>
  );
}

export function OrderPanel({ panel, ov }: { panel: PanelDef; ov: Overview }) {
  const { open_orders: orders, open_positions: positions } = ov.counts;
  return (
    <TermPanel panel={panel}>
      <dl className="term-rows">
        <Row label={term.order.openOrders} testId="count-orders">
          <span className="text-bright">{orders}</span>
        </Row>
        <Row label={term.order.openPositions} testId="count-positions">
          <span className="text-bright">{positions}</span>
        </Row>
      </dl>
      {orders + positions === 0 ? (
        <p className="m-0 text-muted">{term.order.none}</p>
      ) : (
        <ul className="m-0 list-none p-0">
          {positions > 0 ? <Positions profile={ov.profile} /> : null}
          {orders > 0 ? <Orders profile={ov.profile} /> : null}
        </ul>
      )}
      <Link to={tradingHref(ov.profile)} className="text-pri">
        {term.order.toTrading} →
      </Link>
    </TermPanel>
  );
}

function DecisionLine({ d }: { d: Decision }) {
  const rejected = d.outcome === "rejected";
  const failed = d.checks.find((c) => c.check === d.failed_check);
  return (
    <li className="grid grid-cols-[6ch_minmax(0,1fr)] gap-x-1" data-testid="keputusan-row">
      <time dateTime={d.decided_at} title={fmtDateTime(d.decided_at, true)} className="text-muted">
        {fmtClock(d.decided_at).slice(0, 5)}
      </time>
      <span className="flex min-w-0 flex-wrap gap-x-1">
        <span className={`font-bold ${rejected ? "text-loss" : "text-profit"}`}>
          {rejected ? s.trading.rejected : s.trading.approved}
          {rejected && d.failed_check ? ` ${d.failed_check}` : ""}
        </span>
        <span className={d.intent.side === "buy" ? "up" : "down"}>{d.intent.side.toUpperCase()}</span>
        <span className="text-bright">{fmtNum(d.intent.qty)}</span>
        <span>{d.intent.symbol}</span>
        {d.strategy ? <span className="text-muted">{d.strategy}</span> : null}
        {rejected && failed?.detail ? <span className="min-w-0 text-muted [overflow-wrap:anywhere]">· {failed.detail}</span> : null}
      </span>
    </li>
  );
}

export function DecisionPanel({ panel, profile }: { panel: PanelDef; profile: string }) {
  // Own cache key: the Trading screen pages the same endpoint with another limit.
  const q = useQuery({
    queryKey: [...qk.decisions(profile, "all"), "overview"] as const,
    queryFn: () => api.decisions(profile, "all", { limit: DECISIONS }),
    refetchInterval: REFRESH_MS,
  });
  const items = q.data?.items ?? [];
  return (
    <TermPanel panel={panel}>
      {q.isPending ? <Skeleton lines={3} width={60} /> : null}
      {q.error && !q.data ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}
      {q.data && items.length === 0 ? <Empty>{term.keputusan.empty}</Empty> : null}
      {items.length > 0 ? (
        <ol className="m-0 list-none p-0" aria-label={term.panels.keputusan}>
          {items.map((d) => (
            <DecisionLine key={d.id} d={d} />
          ))}
        </ol>
      ) : null}
      <Link to={tradingHref(profile)} className="text-pri">
        {term.keputusan.toTrading} →
      </Link>
    </TermPanel>
  );
}
