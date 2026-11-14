import type { ReactNode } from "react";
import { panelDomId, SPAN_CLASS, type PanelDef } from "../../app/terminal";
import { term } from "../../i18n/term";

interface TermPanelProps {
  panel: PanelDef;
  /** Header text after `n)`; defaults to the panel's name. */
  title?: string;
  children: ReactNode;
}

/**
 * One numbered panel of the terminal overview: an amber header bar `1) AKUN ··· F1` over a dense
 * body. The section is a focusable region so F1..F8 and the command bar can move focus to it.
 */
export function TermPanel({ panel, title, children }: TermPanelProps) {
  const id = panelDomId(panel.id);
  const name = title ?? term.panels[panel.id] ?? panel.id;
  return (
    <section
      id={id}
      tabIndex={-1}
      aria-labelledby={`${id}-title`}
      data-panel={panel.id}
      className={`term-panel ${SPAN_CLASS[panel.span]}`}
    >
      <div className="term-panel-head">
        <h2 id={`${id}-title`} className="m-0 min-w-0 truncate text-[1em] font-bold uppercase">
          {panel.n}) {name}
        </h2>
        <span aria-hidden="true">F{panel.n}</span>
      </div>
      <div className="term-panel-body">{children}</div>
    </section>
  );
}

/** Label/value row: label muted on the left, value right-aligned (wraps under on very narrow panels). */
export function Row({ label, children, testId }: { label: string; children: ReactNode; testId?: string }) {
  return (
    <div className="term-row" data-testid={testId}>
      <dt className="text-muted">{label}</dt>
      <dd className="m-0 min-w-0 text-right [overflow-wrap:anywhere]">{children}</dd>
    </div>
  );
}
