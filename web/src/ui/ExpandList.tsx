import { Fragment, useState, type ReactNode } from "react";
import { s } from "../i18n";
import { useListCursor } from "./useListCursor";

interface ExpandListProps<T> {
  label: string;
  items: readonly T[];
  itemKey: (item: T) => string;
  head: (item: T, open: boolean) => ReactNode;
  detail: (item: T) => ReactNode;
  /** Grid columns of the head button (Tailwind classes), so rows align like a table. */
  grid: string;
  /** Optional separator rendered before an item (e.g. a day rule); not a row. */
  before?: (item: T, prev: T | undefined) => ReactNode;
  initiallyOpen?: string | null;
}

function BeforeRow({ children }: { children: ReactNode }) {
  if (children === null || children === undefined || children === false) return null;
  return <li className="list-none text-muted">{children}</li>;
}

/**
 * Rows that open in place: `▸ head` → `▾ head` + detail. j/k/arrows move, Enter/Space toggle,
 * every row is a real button (touch and screen readers get the same thing).
 */
export function ExpandList<T>({ label, items, itemKey, head, detail, grid, before, initiallyOpen = null }: ExpandListProps<T>) {
  const [open, setOpen] = useState<ReadonlySet<string>>(() => new Set(initiallyOpen ? [initiallyOpen] : []));
  const toggle = (key: string) =>
    setOpen((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  const cursor = useListCursor(items.length, (i) => {
    const item = items[i];
    if (item) toggle(itemKey(item));
  });
  return (
    <ol className="m-0 list-none p-0" onKeyDown={cursor.onKeyDown} aria-label={label}>
      {items.map((item, i) => {
        const key = itemKey(item);
        const isOpen = open.has(key);
        const id = `x-${key.replace(/[^A-Za-z0-9_-]/g, "_")}`;
        return (
          <Fragment key={key}>
            {before ? <BeforeRow>{before(item, items[i - 1])}</BeforeRow> : null}
            <li data-row>
              <button
                type="button"
                tabIndex={i === cursor.index ? 0 : -1}
                aria-expanded={isOpen}
                aria-controls={id}
                title={isOpen ? s.trading.collapse : s.trading.expand}
                onClick={() => {
                  cursor.setIndex(i);
                  toggle(key);
                }}
                onFocus={() => cursor.setIndex(i)}
                className={`focus-inset grid w-full cursor-pointer items-baseline gap-x-1 border-0 bg-transparent p-0 text-left font-[inherit] text-fg hover:bg-bg-2 ${grid} ${isOpen ? "bg-bg-2" : ""}`}
              >
                <span className="text-muted" aria-hidden="true">
                  {isOpen ? "▾" : "▸"}
                </span>
                {head(item, isOpen)}
              </button>
              <div id={id} hidden={!isOpen}>
                {isOpen ? <div className="mb-[0.5lh] ml-[2ch] border-l border-line pl-[2ch]">{detail(item)}</div> : null}
              </div>
            </li>
          </Fragment>
        );
      })}
    </ol>
  );
}
