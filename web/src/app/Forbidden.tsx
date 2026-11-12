import { useEffect } from "react";
import type { ApiError } from "../api/client";
import { s } from "../i18n";

interface Props {
  error: ApiError | null;
  onRetry: () => void;
}

/**
 * 403 from the API in tailnet mode: this device is not on (or not allowed in) the operator's
 * tailnet. Distinct from the 401 token login and from network errors. `r` or the button retries.
 */
export function Forbidden({ error, onRetry }: Props) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "r" && !e.ctrlKey && !e.metaKey && !e.altKey) onRetry();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onRetry]);

  return (
    <main id="main" className="flex min-h-dvh items-start justify-center px-1 pt-[10vh]">
      <section className="pane w-full max-w-[72ch] border-loss" aria-labelledby="forbidden-title" role="alert">
        <div className="pane-title">
          <h1 id="forbidden-title" className="title-text m-0 text-[1em] text-loss">
            TAOS · {s.forbidden.title}
          </h1>
          <span className="title-aside">403</span>
        </div>
        <p className="m-0 text-bright">
          <span className="tag tag-danger">[DENY]</span> {s.forbidden.lead}
        </p>
        <p className="m-0 mt-[0.5lh] text-fg">{s.forbidden.why}</p>
        {error?.message && error.message !== error.code ? (
          <p className="m-0 mt-[0.5lh] text-muted">
            {s.forbidden.server}: <span className="text-fg">{error.message}</span>
          </p>
        ) : null}
        <ol className="m-0 mt-[0.5lh] list-none p-0">
          {s.forbidden.steps.map((step, i) => (
            <li key={step} className="grid grid-cols-[3ch_minmax(0,1fr)]">
              <span className="text-pri">{i + 1}.</span>
              <span>{step}</span>
            </li>
          ))}
        </ol>
        <div className="mt-[0.75lh]">
          <button type="button" className="btn btn-pri" onClick={onRetry} autoFocus>
            [r] {s.forbidden.retry}
          </button>
        </div>
      </section>
    </main>
  );
}
