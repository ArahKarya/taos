import type { ReactNode } from "react";

interface PaneProps {
  title: string;
  /** Hotkey or index shown before the title, like lazygit's numbered panes. */
  hotkey?: string;
  aside?: ReactNode;
  children: ReactNode;
  className?: string;
  id?: string;
  active?: boolean;
}

/** A box with its title set into the top border: `┌─[2] POSISI ──────── aside ─┐`. */
export function Pane({ title, hotkey, aside, children, className = "", id, active }: PaneProps) {
  const headingId = id ? `${id}-title` : undefined;
  return (
    <section className={`pane ${className}`} aria-labelledby={headingId} id={id} data-active={active ? "true" : undefined}>
      <div className="pane-title">
        <h2 id={headingId} className="title-text m-0 text-[1em]">
          {hotkey ? <span className="title-key font-normal">[{hotkey}] </span> : null}
          {title}
        </h2>
        {aside ? <div className="title-aside">{aside}</div> : null}
      </div>
      {children}
    </section>
  );
}
