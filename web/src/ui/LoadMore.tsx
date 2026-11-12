import { fmt, s } from "../i18n";

interface LoadMoreProps {
  loaded: number;
  total: number;
  hasMore: boolean;
  busy: boolean;
  onMore: () => void;
  filtered: boolean;
}

/** `N baris ── Muat lagi ↓` footer of a cursor-paginated list. */
export function LoadMore({ loaded, total, hasMore, busy, onMore, filtered }: LoadMoreProps) {
  if (total === 0) return null;
  return (
    <div className="mt-[0.25lh] flex flex-wrap items-center justify-between gap-x-2 border-t border-dashed border-line pt-[0.25lh] text-muted">
      <span>{filtered ? fmt(s.common.showingFiltered, { n: loaded, total }) : fmt(s.common.showing, { n: total })}</span>
      {hasMore ? (
        <button type="button" className="btn" onClick={onMore} disabled={busy}>
          {busy ? `${s.common.loading}…` : `${s.common.loadMore} ↓`}
        </button>
      ) : (
        <span>── {s.common.noMore}</span>
      )}
    </div>
  );
}
