import { useResearch } from "../../api/queriesU2";
import type { EventFeed, Research, ResearchChannel } from "../../api/typesU2";
import { fmt, s } from "../../i18n";
import { u2 } from "../../i18n/u2";
import { countdown } from "../../lib/countdown";
import { fmtClock, fmtDateTime } from "../../lib/time";
import { Pane } from "../../ui/Pane";
import { Empty, NotAvailable, QueryView } from "../../ui/States";
import { Table, type Column } from "../../ui/Table";
import { Tag, type TagKind } from "../../ui/Tag";
import { useNow } from "../../ui/useNow";
import { BiasTag } from "./EventsPane";

const t = u2.research;
const STATUS_TAG: Record<string, [TagKind, string]> = { no_recorded_problem: ["skip", " -- "], paused: ["warn", "JEDA"], cooldown: ["warn", "WAIT"] };

function Until({ at, now }: { at: string | null; now: number }) {
  const c = countdown(at, now);
  if (!at || !c) return null;
  return <span className="text-muted"> {fmt(t.until, { at: fmtClock(at), t: c.ahead ? c.text : "0s" })}</span>;
}

function Channel({ c, now }: { c: ResearchChannel; now: number }) {
  const [kind, label] = STATUS_TAG[c.status] ?? ["info", c.status.slice(0, 4).toUpperCase()];
  return (
    <li className="border-b border-dashed border-line py-[0.15lh] last:border-0">
      <div className="flex flex-wrap items-baseline gap-x-1">
        <Tag kind={kind} label={label} />
        <span className="font-bold text-bright">{c.name}</span>
        <span className="text-muted">
          {c.tier} · {c.actions.join("/")}
        </span>
        <span className={c.status === "no_recorded_problem" ? "text-muted" : "text-warn"}>{t.status[c.status] ?? c.status}</span>
      </div>
      <div className="pl-[7ch]">
        {c.cooldown ? (
          <div className="text-warn">
            {t.codes[c.cooldown.code] ?? c.cooldown.code}
            <Until at={c.cooldown.until} now={now} />
          </div>
        ) : null}
        {c.pauses.map((p, i) => (
          <div key={`${p.action}-${p.backend}-${i}`} className="text-warn">
            {fmt(t.pausedAction, { action: p.action, backend: p.backend, code: t.codes[p.code] ?? p.code })}
            <Until at={p.until} now={now} />
          </div>
        ))}
        {c.domains.length > 0 ? (
          <div className="[overflow-wrap:anywhere]">
            <span className="text-muted">{t.domains}:</span> {c.domains.join(", ")}
          </div>
        ) : null}
        {c.requires_secrets.length > 0 ? (
          <div>
            <span className="text-muted">{t.secrets}:</span> <span className="text-fg">{c.requires_secrets.join(", ")}</span>
          </div>
        ) : null}
        {c.optional_secrets.length > 0 ? (
          <div>
            <span className="text-muted">{t.optionalSecrets}:</span> {c.optional_secrets.join(", ")}
          </div>
        ) : null}
      </div>
    </li>
  );
}

const feedCols: Column<EventFeed>[] = [
  { key: "strategy", label: t.feedCols.strategy, primary: true, render: (f) => f.strategy },
  { key: "symbol", label: t.feedCols.symbol, render: (f) => f.symbol },
  { key: "attempt", label: t.feedCols.attempt, render: (f) => <span className="text-muted">{f.last_attempt_at ? fmtDateTime(f.last_attempt_at) : "-"}</span> },
  {
    key: "outcome",
    label: t.feedCols.outcome,
    render: (f) => (f.last_outcome ? <span className={f.last_outcome === "failed" || f.last_outcome === "rejected" ? "text-loss" : f.last_outcome === "ok" ? "text-profit" : "text-muted"}>{t.outcome[f.last_outcome] ?? f.last_outcome}</span> : <span className="text-muted">-</span>),
  },
  { key: "event", label: t.feedCols.event, render: (f) => <span className="text-muted">{f.last_event_at ? fmtDateTime(f.last_event_at) : "-"}</span> },
  { key: "bias", label: t.feedCols.bias, render: (f) => (f.last_bias ? <BiasTag bias={f.last_bias} /> : <span className="text-muted">-</span>) },
];

function Body({ d }: { d: Research }) {
  const now = useNow(1000);
  return (
    <div className="flex flex-col gap-[0.25lh]">
      {!d.state_available ? <NotAvailable>{t.stateNa}</NotAvailable> : null}
      {d.channels.length === 0 ? (
        <Empty>{t.channelsEmpty}</Empty>
      ) : (
        <ul className="m-0 list-none p-0">
          {d.channels.map((c) => (
            <Channel key={c.name} c={c} now={now} />
          ))}
        </ul>
      )}
      <p className="m-0 text-muted">{fmt(t.budget, { calls: d.budget.max_calls, min: d.budget.window_minutes, web: d.budget.web_search ? s.common.yes : s.common.no })}</p>
      <p className="m-0 text-muted">
        <span aria-hidden="true">※ </span>
        {t.statusNote}
      </p>
      <div>
        <div className="text-muted">── {t.feeds}</div>
        {d.event_feeds.length === 0 ? <Empty>{t.feedsEmpty}</Empty> : <Table caption={t.feeds} columns={feedCols} rows={d.event_feeds} rowKey={(f) => `${f.strategy}/${f.symbol}`} />}
      </div>
    </div>
  );
}

export function ChannelsPane({ profile }: { profile: string }) {
  const q = useResearch(profile);
  return (
    <Pane title={t.channels} id="channels">
      <QueryView query={q} lines={4}>
        {(r) => <Body d={r.data} />}
      </QueryView>
    </Pane>
  );
}
