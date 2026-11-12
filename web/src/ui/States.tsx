import type { ReactNode } from "react";
import { ApiError } from "../api/client";
import { fmt, s } from "../i18n";

export function errorText(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === "network") return s.errors.network;
    if (error.status === 404) return s.errors.notFound;
    if (error.status === 503) return fmt(s.errors.unavailable, { msg: error.message });
    if (error.status === 429) return s.errors.rateLimited;
    return fmt(s.errors.generic, { code: `${error.status} ${error.code}` });
  }
  return fmt(s.errors.generic, { code: "client" });
}

/** Skeleton lines in the same cell grid as the content they stand in for. */
export function Skeleton({ lines = 3, width = 40 }: { lines?: number; width?: number }) {
  return (
    <div role="status" aria-live="polite" className="skeleton">
      <span className="sr-only">{s.common.loading}</span>
      {Array.from({ length: lines }, (_, i) => (
        <div key={i} aria-hidden="true" className="overflow-hidden whitespace-nowrap">
          {"░".repeat(Math.max(8, width - ((i * 7) % 13)))}
        </div>
      ))}
    </div>
  );
}

export function ErrorState({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  return (
    <div role="alert" className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
      <span className="tag tag-fail">[FAIL]</span>
      <span className="text-bright">{s.errors.title}:</span>
      <span className="min-w-0 flex-1">{errorText(error)}</span>
      {onRetry ? (
        <button type="button" className="btn" onClick={onRetry}>
          <span className="keycap">r</span> {s.common.retry}
        </button>
      ) : null}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return (
    <p className="m-0 text-muted">
      <span aria-hidden="true">· </span>
      {children}
    </p>
  );
}

/** "belum tersedia": something the brief wants that the API contract does not provide yet. */
export function NotAvailable({ children }: { children: ReactNode }) {
  return (
    <p className="m-0 text-muted">
      <span className="tag tag-skip">[ N/A]</span> {children}
    </p>
  );
}

interface QueryViewProps<T> {
  query: { data: T | undefined; error: unknown; isPending: boolean; refetch: () => unknown };
  lines?: number;
  isEmpty?: (data: T) => boolean;
  empty?: ReactNode;
  children: (data: T) => ReactNode;
}

/** Loading / error / empty / data, in that order, for every data view. */
export function QueryView<T>({ query, lines = 3, isEmpty, empty, children }: QueryViewProps<T>) {
  if (query.isPending) return <Skeleton lines={lines} />;
  if (query.error || query.data === undefined) {
    return <ErrorState error={query.error} onRetry={() => void query.refetch()} />;
  }
  if (isEmpty?.(query.data)) return <Empty>{empty}</Empty>;
  return <>{children(query.data)}</>;
}
