import { useState } from "react";
import { Link } from "react-router";
import { useActor } from "../../../actions/actor";
import { Identity } from "../../../actions/Identity";
import { ApiError } from "../../../api/client";
import { useSource, useVersions } from "../../../api/queriesU4strategy";
import type { StrategyVersion } from "../../../api/typesU4";
import { fmt } from "../../../i18n";
import { cannotActText } from "../../../i18n/u3";
import { u4s } from "../../../i18n/u4strategy";
import { shortSha } from "../../../lib/editor";
import { fmtDateTime } from "../../../lib/time";
import { Pane } from "../../../ui/Pane";
import { Empty, ErrorState, NotAvailable, Skeleton } from "../../../ui/States";
import { Tag, type TagKind } from "../../../ui/Tag";
import { strategyHref } from "../bits";
import { DiffPane } from "./DiffView";
import { useActivate } from "./LifecycleButtons";
import type { Ctx } from "./specs";

const KIND_TAG: Record<string, TagKind> = { activated: "ok", staged: "warn", archived: "off", baseline: "skip", created: "info", saved: "info", restored: "info" };

interface RowProps {
  v: StrategyVersion;
  prev: StrategyVersion | null;
  c: Ctx;
  canAct: boolean;
  onDiff: (from: string, to: string) => void;
  onActivate: (v: StrategyVersion) => void;
  busy: boolean;
}

function Row({ v, prev, c, canAct, onDiff, onActivate, busy }: RowProps) {
  const t = u4s.versionsPane;
  const p = encodeURIComponent(c.profile);
  return (
    <li className="border-b border-dashed border-line py-[0.25lh] last:border-b-0" data-testid="version-row">
      <div className="flex flex-wrap items-center gap-x-1">
        <Tag kind={KIND_TAG[v.kind] ?? "info"} label={(t.kind[v.kind] ?? v.kind.toUpperCase()).slice(0, 5)} title={t.kindWord[v.kind] ?? v.kind} />
        <span className="font-bold text-bright">#{v.id}</span>
        <span className="text-muted">{v.status ?? "-"}</span>
        <span className="text-muted">sha256 {shortSha(v.sha256)}…</span>
        <span className="text-muted">{v.bytes} B</span>
        {v.live ? <span className="tag tag-ok">[{t.live}]</span> : null}
        {v.reviewed ? <span className="tag tag-info">[{t.reviewed}]</span> : null}
      </div>
      <div className="text-muted">
        {fmtDateTime(v.created_at)}
        {v.login ? ` · ${fmt(t.by, { who: v.login })}` : ""} · {t.kindWord[v.kind] ?? v.kind}
      </div>
      <div className="mt-[0.15lh] flex flex-wrap gap-x-2 gap-y-[0.15lh]">
        {!v.live ? (
          <button type="button" className="btn btn-sm" onClick={() => onDiff("live", String(v.id))}>
            {t.diffLive}
          </button>
        ) : null}
        {prev ? (
          <button type="button" className="btn btn-sm" onClick={() => onDiff(String(prev.id), String(v.id))}>
            {t.diffPrev}
          </button>
        ) : null}
        {!v.live && c.status !== "archived" ? (
          <Link className="btn btn-sm no-underline" to={`${strategyHref(c.profile, c.name, "edit")}?dari=${v.id}`}>
            {t.restore}
          </Link>
        ) : null}
        <Link className="btn btn-sm no-underline" to={`/strategi/${p}/${encodeURIComponent(c.name)}?bt=${v.id}#backtest`}>
          {t.backtest}
        </Link>
        {!v.live && c.status !== "archived" ? (
          <button type="button" className="btn btn-sm btn-warn" disabled={!canAct || busy || !v.sha256} onClick={() => onActivate(v)}>
            {t.activate}…
          </button>
        ) : null}
      </div>
    </li>
  );
}

export function VersionsTab({ c }: { c: Omit<Ctx, "status"> }) {
  const q = useVersions(c.profile, c.name);
  const src = useSource(c.profile, c.name);
  const actor = useActor(c.profile);
  const ctx: Ctx = { ...c, status: src.data?.data.status ?? null };
  const activate = useActivate(ctx);
  const [diff, setDiff] = useState<{ from: string; to: string } | null>(null);
  const na = q.error instanceof ApiError && q.error.status === 503;
  const items = q.data?.items ?? [];
  return (
    <div className="flex flex-col gap-[0.25lh]">
      {diff ? <DiffPane profile={c.profile} name={c.name} from={diff.from} to={diff.to} onClose={() => setDiff(null)} /> : null}
      <Pane title={u4s.versionsTitle} id="versions" aside={items.length ? <span>{items.length}</span> : null}>
        {q.isPending ? <Skeleton lines={4} /> : null}
        {na ? <NotAvailable>{u4s.versionsPane.na}</NotAvailable> : null}
        {q.error && !na ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}
        {q.data && items.length === 0 ? <Empty>{u4s.versionsPane.empty}</Empty> : null}
        {items.length > 0 ? (
          <ul className="m-0 list-none p-0">
            {items.map((v, i) => (
              <Row
                key={v.id}
                v={v}
                prev={items[i + 1] ?? null}
                c={ctx}
                canAct={actor.canAct}
                busy={activate.busy}
                onDiff={(from, to) => setDiff({ from, to })}
                onActivate={(x) => void activate.open({ versionId: x.id, sha: x.sha256 })}
              />
            ))}
          </ul>
        ) : null}
        {activate.problem ? (
          <p className="m-0 text-warn" role="alert" data-testid="activate-why">
            {activate.problem}
          </p>
        ) : null}
        {!actor.canAct ? <p className="m-0 text-muted">{cannotActText(actor.reasonCode)}</p> : null}
        <Identity actor={actor} className="mt-[0.25lh]" />
      </Pane>
    </div>
  );
}
