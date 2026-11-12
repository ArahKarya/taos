import { ApiError } from "../../api/client";
import { usePromotionHistory } from "../../api/queriesU5";
import type { PromotionEvent } from "../../api/typesU5";
import { fmt } from "../../i18n";
import { errorText } from "../../i18n/u3";
import { u5 } from "../../i18n/u5";
import { fmtDateTime } from "../../lib/time";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, NotAvailable, Skeleton } from "../../ui/States";
import { Tag, type TagKind } from "../../ui/Tag";

const t = u5.history;
const KIND: Record<string, TagKind> = { staged: "info", cancelled: "skip", applied: "warn", demoted: "ok", refused: "fail", failed: "danger" };

function Row({ e }: { e: PromotionEvent }) {
  return (
    <li data-testid="promo-event">
      <span className="text-muted">{fmtDateTime(e.at)}</span> <Tag kind={KIND[e.event] ?? "info"} label={t.events[e.event] ?? e.event.slice(0, 4).toUpperCase()} />{" "}
      <span className="text-bright">
        {e.from_mode ?? "?"} → {e.to_mode ?? "?"}
      </span>
      <span className="text-muted"> · {fmt(t.by, { actor: e.login ?? e.actor, source: e.source })}</span>
      {e.event === "refused" || e.event === "failed" ? <span className="block text-warn">{errorText("refused", e.code)}</span> : null}
      {e.failed.length > 0 ? <span className="block text-muted">{fmt(t.failed, { items: e.failed.join(", ") })}</span> : null}
      {e.backup ? <span className="block text-muted">backup {e.backup}</span> : null}
    </li>
  );
}

export function HistoryPane({ profile }: { profile: string }) {
  const q = usePromotionHistory(profile);
  const items = q.data?.pages.flatMap((pg) => pg.items) ?? [];
  const na = q.error instanceof ApiError && q.error.status === 503;
  return (
    <Pane title={u5.pane.history} id="promo-history" aside={q.data ? <span>{items.length}</span> : null}>
      {q.isPending ? <Skeleton lines={3} /> : na ? <NotAvailable>{t.unavailable}</NotAvailable> : q.error ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : items.length === 0 ? <Empty>{t.empty}</Empty> : null}
      {items.length > 0 ? (
        <ul className="records m-0 list-none p-0">
          {items.map((e) => (
            <Row key={e.id} e={e} />
          ))}
        </ul>
      ) : null}
      {q.hasNextPage ? (
        <button type="button" className="btn mt-[0.25lh]" disabled={q.isFetchingNextPage} onClick={() => void q.fetchNextPage()}>
          {t.more}
        </button>
      ) : null}
    </Pane>
  );
}
