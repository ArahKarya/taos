import type { CheckItem } from "../../api/typesU5";
import { fmt } from "../../i18n";
import { checkLabel, u5 } from "../../i18n/u5";
import { checkTag } from "../../lib/promotion";
import { Empty } from "../../ui/States";
import { Tag } from "../../ui/Tag";

/** One `[ OK ]/[FAIL]/[ ?? ]` row: label, value vs threshold, detail, source. */
function Row({ c }: { c: CheckItem }) {
  const tag = checkTag(c.status);
  return (
    <li className="promo-check" data-status={c.status} data-testid={`check-${c.id}`}>
      <Tag kind={tag.kind} label={tag.label} />
      <span className="min-w-0">
        <span className={c.status === "pass" ? "text-fg" : "font-bold text-bright"}>{checkLabel(c.id, c.label)}</span>
        <span className="text-muted"> · {u5.check.source[c.source] ?? c.source}</span>
        {c.detail ? <span className="block text-muted [overflow-wrap:anywhere]">{c.detail}</span> : null}
      </span>
      <span className="promo-check-val">
        {c.value !== null ? (
          <>
            <span className="text-muted">{u5.check.value} </span>
            <span className="text-bright">{c.value}</span>
          </>
        ) : null}
        {c.threshold !== null ? (
          <>
            <span className="text-muted"> · {u5.check.threshold} </span>
            <span>{c.threshold}</span>
          </>
        ) : null}
      </span>
    </li>
  );
}

export function Checklist({ items, blockedBy }: { items: readonly CheckItem[]; blockedBy: readonly string[] }) {
  if (items.length === 0) return <Empty>{u5.check.empty}</Empty>;
  const labelOf = (id: string) => checkLabel(id, items.find((c) => c.id === id)?.label ?? id);
  return (
    <>
      <ul className="m-0 list-none p-0" aria-label={u5.pane.checklist}>
        {items.map((c) => (
          <Row key={c.id} c={c} />
        ))}
      </ul>
      {blockedBy.length > 0 ? (
        <p className="m-0 mt-[0.25lh] text-warn" data-testid="blocked-by">
          {fmt(u5.next.blocked, { items: blockedBy.map(labelOf).join(", ") })}
        </p>
      ) : null}
      <p className="m-0 text-muted">
        {u5.check.unknownNote} {u5.check.noOverride}
      </p>
    </>
  );
}
