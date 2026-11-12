import { useActivity } from "../../api/queries";
import { s } from "../../i18n";
import { mergeActivity, type ActivityItem } from "../../lib/activity";
import { fmtNum, fmtPrice } from "../../lib/decimal";
import { fmtClock, fmtDateTime } from "../../lib/time";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, Skeleton } from "../../ui/States";

function Line({ item, showProfile }: { item: ActivityItem; showProfile: boolean }) {
  const time = (
    <time dateTime={item.at} title={fmtDateTime(item.at, true)} className="text-muted">
      {fmtClock(item.at)}
    </time>
  );
  const who = showProfile ? <span className="text-pri">{item.profile}</span> : null;
  if (item.kind === "fill") {
    const f = item.fill;
    return (
      <li className="grid grid-cols-[9ch_minmax(0,1fr)]">
        {time}
        <span className="flex flex-wrap gap-x-1">
        {who}
        <span className="tag tag-info">FILL </span>
        <span className={f.side === "buy" ? "up" : "down"}>{f.side.padEnd(4, " ")}</span>
        <span className="text-bright">{fmtNum(f.qty)}</span>
        <span>{f.symbol}</span>
        <span className="text-muted">@</span>
        <span className="text-bright">{fmtPrice(f.price, f.symbol)}</span>
        <span className="text-muted">{f.role}</span>
        </span>
      </li>
    );
  }
  const d = item.decision;
  const rejected = d.outcome === "rejected";
  const failed = d.checks.find((c) => c.check === d.failed_check);
  return (
    <li className="grid grid-cols-[9ch_minmax(0,1fr)]">
      {time}
      <span className="flex flex-wrap gap-x-1">
      {who}
      <span className={`tag ${rejected ? "tag-fail" : "tag-ok"}`}>{rejected ? s.trading.rejected : s.trading.approved}</span>
      {rejected && d.failed_check ? <span className="text-loss font-bold">{d.failed_check}</span> : null}
      <span className={d.intent.side === "buy" ? "up" : "down"}>{d.intent.side}</span>
      <span className="text-bright">{fmtNum(d.intent.qty)}</span>
      <span>{d.intent.symbol}</span>
      {rejected && failed?.detail ? <span className="min-w-0 text-muted">{failed.detail}</span> : null}
      </span>
    </li>
  );
}

/** tail -f of fills and risk decisions across the visible profiles. */
export function Activity({ profiles }: { profiles: readonly string[] }) {
  const { fills, decisions } = useActivity(profiles);
  const all = [...fills, ...decisions];
  const pending = all.some((q) => q.isPending);
  const errors = all.filter((q) => q.error && !q.data);
  const items = mergeActivity(
    profiles.map((profile, i) => ({
      profile,
      fills: fills[i]?.data?.items ?? [],
      decisions: decisions[i]?.data?.items ?? [],
    })),
  );
  return (
    <Pane title={s.overview.activity} id="activity" aside={<span>tail</span>}>
      {pending && items.length === 0 ? <Skeleton lines={4} width={60} /> : null}
      {!pending && items.length === 0 && errors.length === 0 ? <Empty>{s.overview.activityEmpty}</Empty> : null}
      {items.length > 0 ? (
        <ol className="m-0 list-none p-0" aria-live="off">
          {items.map((item) => (
            <Line key={item.key} item={item} showProfile={profiles.length > 1} />
          ))}
        </ol>
      ) : null}
      {errors.slice(0, 1).map((q, i) => (
        <ErrorState key={i} error={q.error} onRetry={() => void q.refetch()} />
      ))}
    </Pane>
  );
}
