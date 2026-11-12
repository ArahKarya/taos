import { useCallback, useState, type KeyboardEvent } from "react";

export interface ListCursor {
  index: number;
  setIndex: (i: number) => void;
  onKeyDown: (e: KeyboardEvent) => void;
}

/** Pure step function so the j/k/arrow behaviour is unit-testable. */
export function stepCursor(key: string, index: number, length: number): number | null {
  if (length === 0) return null;
  switch (key) {
    case "j":
    case "ArrowDown":
      return Math.min(index + 1, length - 1);
    case "k":
    case "ArrowUp":
      return Math.max(index - 1, 0);
    case "Home":
      return 0;
    case "End":
      return length - 1;
    default:
      return null;
  }
}

/**
 * Row cursor for a list or table container: j/k or arrows move, Home/End jump, Enter activates.
 * Rows are found by `[data-row]` so the DOM focus follows the cursor (visible focus ring).
 */
export function useListCursor(length: number, onActivate?: (index: number) => void): ListCursor {
  const [index, setIndex] = useState(0);
  const onKeyDown = useCallback(
    (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "Enter" || e.key === " ") {
        const target = e.target as HTMLElement;
        if (target.closest("[data-row]") && onActivate && target.tagName !== "BUTTON" && target.tagName !== "A") {
          e.preventDefault();
          onActivate(index);
        }
        return;
      }
      const next = stepCursor(e.key, index, length);
      if (next === null) return;
      e.preventDefault();
      e.stopPropagation();
      setIndex(next);
      const container = e.currentTarget as HTMLElement;
      const row = container.querySelectorAll<HTMLElement>("[data-row]")[next];
      const focusable = row?.matches("[tabindex],button,a") ? row : row?.querySelector<HTMLElement>("button,a,[tabindex]");
      (focusable ?? row)?.focus();
      row?.scrollIntoView({ block: "nearest" });
    },
    [index, length, onActivate],
  );
  return { index: Math.min(index, Math.max(length - 1, 0)), setIndex, onKeyDown };
}
