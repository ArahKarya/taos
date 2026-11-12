import type { ReactNode } from "react";
import { useListCursor } from "./useListCursor";

export interface Column<T> {
  key: string;
  label: string;
  num?: boolean;
  /** The record's title line when the table is stacked on a phone. */
  primary?: boolean;
  hideStacked?: boolean;
  /** When every row is empty for this column, the column is dropped (keeps tables narrow). */
  empty?: (row: T) => boolean;
  render: (row: T) => ReactNode;
}

interface TableProps<T> {
  caption: string;
  columns: readonly Column<T>[];
  rows: readonly T[];
  rowKey: (row: T) => string;
  selectedKey?: string | null;
  onSelect?: (row: T) => void;
  rowClass?: (row: T) => string;
}

/**
 * Aligned monospace columns with a header rule. j/k/arrows move the row cursor, Enter selects.
 * Below 56rem the same DOM reflows into stacked `label  value` records (see .tbl-stack).
 */
export function Table<T>({ caption, columns: allColumns, rows, rowKey, selectedKey, onSelect, rowClass }: TableProps<T>) {
  const columns = allColumns.filter((c) => !c.empty || rows.some((r) => !c.empty?.(r)));
  const cursor = useListCursor(rows.length, onSelect ? (i) => rows[i] && onSelect(rows[i]) : undefined);
  return (
    <div className="tbl-scroll" onKeyDown={cursor.onKeyDown}>
      <table className="tbl tbl-stack">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c.key} scope="col" className={c.num ? "num" : undefined}>
                {c.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => {
            const key = rowKey(row);
            const selected = selectedKey === key;
            return (
              <tr
                key={key}
                data-row
                tabIndex={i === cursor.index ? 0 : -1}
                data-selected={selected ? "true" : undefined}
                aria-current={selected ? "true" : undefined}
                className={`focus-inset ${onSelect ? "clickable" : ""} ${rowClass?.(row) ?? ""}`}
                onClick={onSelect ? () => {
                  cursor.setIndex(i);
                  onSelect(row);
                } : undefined}
                onFocus={() => cursor.setIndex(i)}
              >
                {columns.map((c) => (
                  <td
                    key={c.key}
                    className={c.num ? "num" : undefined}
                    data-label={c.label}
                    data-primary={c.primary ? "" : undefined}
                    data-hide-stacked={c.hideStacked ? "" : undefined}
                  >
                    {c.render(row)}
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
