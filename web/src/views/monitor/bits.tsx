import type { ActivityKind } from "../../api/typesMonitor";
import { mon } from "../../i18n/monitor";
import type { Tone } from "../../lib/monitor";
import { blocks } from "../../ui/Meter";

/** Kind label `[LLM]`, coloured per kind; the text carries the meaning, not only the colour. */
export function KindLabel({ kind }: { kind: ActivityKind }) {
  return <span className={`mon-kind mon-k-${kind}`}>{(mon.filter[kind] ?? kind).toUpperCase()}</span>;
}

export const TONE_CLASS: Record<Tone, string> = {
  ok: "text-profit",
  bad: "text-loss",
  muted: "text-muted",
  warn: "text-pri",
  plain: "text-fg",
};

/** `█████░░░░░` of `pct` (0..100), hidden from assistive tech: the text next to it says the same. */
export function Bar({ pct, cells = 24 }: { pct: number; cells?: number }) {
  const b = blocks(Math.min(100, Math.max(0, pct)), cells);
  return (
    <span aria-hidden="true" className="mon-bar">
      <span className="text-pri">{b.full}</span>
      <span className="text-muted">{b.empty}</span>
    </span>
  );
}
