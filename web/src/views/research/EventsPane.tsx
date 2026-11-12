import { useMemo } from "react";
import { ApiError } from "../../api/client";
import { useEvents } from "../../api/queriesU2";
import type { EventSignal } from "../../api/typesU2";
import { fmt } from "../../i18n";
import { u2 } from "../../i18n/u2";
import { countdown } from "../../lib/countdown";
import { fmtNum } from "../../lib/decimal";
import { fmtDateTime } from "../../lib/time";
import { LoadMore } from "../../ui/LoadMore";
import { Meter } from "../../ui/Meter";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, NotAvailable, Skeleton } from "../../ui/States";
import { Tag, type TagKind } from "../../ui/Tag";
import { useNow } from "../../ui/useNow";

const t = u2.research;
const BIAS_TAG: Record<string, [TagKind, string]> = { bullish: ["ok", "▲"], bearish: ["fail", "▼"], neutral: ["skip", "·"] };

export function BiasTag({ bias }: { bias: string }) {
  const [kind, glyph] = BIAS_TAG[bias] ?? ["info", "?"];
  return (
    <span className="whitespace-nowrap">
      <Tag kind={kind} label={t.bias[bias] ?? bias.slice(0, 4).toUpperCase()} /> <span className={kind === "ok" ? "up" : kind === "fail" ? "down" : "text-muted"} aria-hidden="true">{glyph}</span>
    </span>
  );
}

function Expiry({ e, now }: { e: EventSignal; now: number }) {
  const c = countdown(e.expires_at, now);
  if (!c) return <span className="text-muted">-</span>;
  return c.ahead ? <span className="text-bright">{fmt(t.expiresIn, { t: c.text })}</span> : <span className="text-muted">{fmt(t.expired, { t: c.text })}</span>;
}

function EventRow({ e, now }: { e: EventSignal; now: number }) {
  const live = (countdown(e.expires_at, now)?.ahead ?? false) && e.active;
  return (
    <li className={`border-b border-dashed border-line py-[0.25lh] last:border-0 ${live ? "shadow-[inset_2px_0_0_var(--pri)] pl-[1ch]" : ""}`}>
      <div className="flex flex-wrap items-baseline gap-x-2">
        <BiasTag bias={e.bias} />
        <span className="font-bold text-bright">{e.symbol}</span>
        <span className="text-muted">{e.strategy}</span>
        <Meter used={e.confidence} limit="1" label={`${t.confidence} ${e.symbol}`} cells={10} tone="neutral" caption={`${t.confidence} ${fmtNum(e.confidence)}`} />
        <Expiry e={e} now={now} />
      </div>
      <div className="text-muted">
        {fmt(t.classified, { at: fmtDateTime(e.classified_at) })} · {e.model} · {fmtNum(e.cost_usd)} USD
      </div>
      {e.sources.length > 0 ? (
        <ul className="m-0 list-none p-0 pl-[2ch]" aria-label={t.sources}>
          {e.sources.map((src) => (
            <li key={src.id} className="[overflow-wrap:anywhere]">
              <span className="text-info">{src.channel}</span> <span className="text-fg">{src.title ?? "-"}</span>
              {src.url ? <span className="block text-muted" title={t.linkNote}>{src.url}</span> : null}
            </li>
          ))}
        </ul>
      ) : null}
    </li>
  );
}

export function EventsPane({ profile }: { profile: string }) {
  const q = useEvents(profile);
  const now = useNow(1000);
  const all = useMemo(() => q.data?.pages.flatMap((p) => p.items) ?? [], [q.data]);
  const na = q.error instanceof ApiError && q.error.status === 503;
  const active = all.filter((e) => e.active).length;
  return (
    <Pane title={t.events} id="events" aside={q.data ? <span>{active} aktif · {all.length}</span> : null}>
      {q.isPending ? <Skeleton lines={4} /> : null}
      {na ? <NotAvailable>{t.eventsNa}</NotAvailable> : null}
      {q.error && !na && !q.data ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}
      {q.data && all.length === 0 ? <Empty>{t.eventsEmpty}</Empty> : null}
      {all.length > 0 ? (
        <ul className="m-0 list-none p-0">
          {all.map((e) => (
            <EventRow key={e.id} e={e} now={now} />
          ))}
        </ul>
      ) : null}
      <LoadMore loaded={all.length} total={all.length} hasMore={!!q.hasNextPage} busy={q.isFetchingNextPage} onMore={() => void q.fetchNextPage()} filtered={false} />
    </Pane>
  );
}
