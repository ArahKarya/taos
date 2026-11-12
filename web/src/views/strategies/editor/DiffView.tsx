import { useState } from "react";
import { useDiff } from "../../../api/queriesU4strategy";
import type { StrategyDiff } from "../../../api/typesU4";
import { fmt } from "../../../i18n";
import { u4s } from "../../../i18n/u4strategy";
import { parseUnifiedDiff, sideBySide, type DiffRow } from "../../../lib/editor";
import { Pane } from "../../../ui/Pane";
import { Empty, ErrorState, Skeleton } from "../../../ui/States";

const MARK: Record<string, string> = { add: "+", del: "-", ctx: " ", hunk: "", meta: "" };
const refLabel = (ref: string) => (ref === "live" ? u4s.diff.live : `#${ref}`);

function Unified({ rows }: { rows: DiffRow[] }) {
  return (
    <table className="diff-table" data-testid="diff-unified">
      <tbody>
        {rows.map((r, i) => (
          <tr key={i} data-kind={r.kind}>
            <td className="diff-no">{r.oldNo ?? ""}</td>
            <td className="diff-no">{r.newNo ?? ""}</td>
            <td className="diff-text">
              {MARK[r.kind]}
              {r.text}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Split({ rows }: { rows: DiffRow[] }) {
  const pairs = sideBySide(rows);
  return (
    <table className="diff-table" data-testid="diff-split">
      <tbody>
        {pairs.map((p, i) =>
          p.kind === "hunk" ? (
            <tr key={i} data-kind="hunk">
              <td colSpan={4}>{p.hunk}</td>
            </tr>
          ) : (
            <tr key={i}>
              <td className="diff-no">{p.left?.oldNo ?? ""}</td>
              <td className="diff-text" data-kind={p.left?.kind === "del" ? "del" : undefined}>
                {p.left ? `${MARK[p.left.kind === "del" ? "del" : "ctx"]}${p.left.text}` : ""}
              </td>
              <td className="diff-no diff-split">{p.right?.newNo ?? ""}</td>
              <td className="diff-text" data-kind={p.right?.kind === "add" ? "add" : undefined}>
                {p.right ? `${MARK[p.right.kind === "add" ? "add" : "ctx"]}${p.right.text}` : ""}
              </td>
            </tr>
          ),
        )}
      </tbody>
    </table>
  );
}

export function DiffBody({ d }: { d: StrategyDiff }) {
  const [split, setSplit] = useState(false);
  if (d.identical) return <Empty>{u4s.diff.identical}</Empty>;
  const rows = parseUnifiedDiff(d.diff);
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <div className="flex flex-wrap items-center gap-x-2" role="group" aria-label={u4s.diff.pane}>
        <span>
          <span className="up">+{d.added}</span> <span className="down">−{d.removed}</span>
        </span>
        <button type="button" className="btn btn-sm" aria-pressed={!split} onClick={() => setSplit(false)}>
          {u4s.diff.unified}
        </button>
        <button type="button" className="btn btn-sm" aria-pressed={split} onClick={() => setSplit(true)}>
          {u4s.diff.split}
        </button>
      </div>
      <div className="diff-box" tabIndex={0} aria-label={fmt(u4s.diff.pane, { from: refLabel(d.from.ref), to: refLabel(d.to.ref) })}>
        {split ? <Split rows={rows} /> : <Unified rows={rows} />}
      </div>
      {d.truncated ? <p className="m-0 text-warn">{u4s.diff.truncated}</p> : null}
    </div>
  );
}

export function DiffPane({ profile, name, from, to, onClose }: { profile: string; name: string; from: string; to: string; onClose: () => void }) {
  const q = useDiff(profile, name, from, to);
  return (
    <Pane
      title={fmt(u4s.diff.pane, { from: refLabel(from), to: refLabel(to) })}
      id="diff"
      aside={
        <button type="button" className="focus-inset cursor-pointer border-0 bg-transparent font-[inherit] text-pri" onClick={onClose}>
          {u4s.diff.close}
        </button>
      }
    >
      {q.isPending ? <Skeleton lines={6} /> : q.error || !q.data ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : <DiffBody d={q.data.data} />}
    </Pane>
  );
}
