import type { ReactNode } from "react";

/** `Judul › profil › bagian` line at the top of a view, the view's h1. */
export function ViewTitle({ title, crumbs = [], aside }: { title: string; crumbs?: readonly ReactNode[]; aside?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-baseline gap-x-2">
      <h1 className="m-0 flex min-w-0 flex-wrap items-center gap-x-1 text-[1em] font-normal text-muted">
        <span className="font-bold text-pri">{title}</span>
        {crumbs.map((c, i) => (
          <span key={i} className="flex min-w-0 items-center gap-x-1">
            <span aria-hidden="true">›</span>
            <span className="min-w-0 truncate text-bright">{c}</span>
          </span>
        ))}
      </h1>
      {aside ? <div className="ml-auto text-muted">{aside}</div> : null}
    </div>
  );
}
