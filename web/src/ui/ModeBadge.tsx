import type { Mode } from "../api/types";

const CLASS: Record<Mode, string> = {
  paper: "text-muted",
  shadow: "text-info",
  live_micro: "tag-warn",
  live: "tag-danger",
};

/**
 * `[PAPER]` dim, `[SHADOW]` cyan, `[LIVE_MICRO]` inverse yellow, `[LIVE]` inverse red.
 * Live additionally turns the whole status line red (see StatusLine).
 */
export function ModeBadge({ mode }: { mode: Mode | null | undefined }) {
  if (!mode) return <span className="tag text-muted">[ ?? ]</span>;
  return (
    <span className={`tag ${CLASS[mode]}`} data-mode={mode}>
      [{mode.toUpperCase()}]
    </span>
  );
}
