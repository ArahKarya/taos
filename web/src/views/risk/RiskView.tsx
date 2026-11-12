import { qk, useBadCursorReset, useKillHistory, useOverview, useRisk } from "../../api/queries";
import type { KillEvent, RiskLimit } from "../../api/types";
import { useCurrentProfile } from "../../app/profile";
import { checkName, padCheck, s } from "../../i18n";
import { fmtNum, fmtPct, isDecimal, normalize } from "../../lib/decimal";
import { Meter } from "../../ui/Meter";
import { ModeBadge } from "../../ui/ModeBadge";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, QueryView, Skeleton } from "../../ui/States";
import { fmtDateTime } from "../../lib/time";
import { LoadMore } from "../trading/DecisionsPane";
import { Table, type Column } from "../../ui/Table";
import { Tag } from "../../ui/Tag";

const UNIT: Record<string, string> = { pct: "%", quote: " quote", usd: " USD", x: "x", s: " s", count: "", bool: "", value: "" };

export function limitText(value: string | null, unit: string): string {
  if (value === null) return "-";
  if (unit === "bool") return value === "true" ? s.common.yes : value === "false" ? s.common.no : value;
  if (!isDecimal(value)) return value;
  // Usage percentages arrive unrounded ("4.9545454545..."); two decimals are plenty for a meter.
  const shown = unit === "pct" ? normalize(fmtPct(value, 2).replace("%", "").replace(/,/g, "")) : value;
  return `${fmtNum(shown)}${UNIT[unit] ?? ` ${unit}`}`;
}

/** Translated by `note_code`; an unknown code falls back to the server's text. */
export function limitNote(l: RiskLimit): string | null {
  return (l.note_code ? s.risk.noteCodes[l.note_code] : undefined) ?? l.note;
}

function Usage({ l }: { l: RiskLimit }) {
  if (l.value === null) return <span className="text-muted">{s.risk.notSet}</span>;
  if (l.used === null || l.unit === "bool") {
    const note = limitNote(l);
    return <span className="text-muted">{note ?? (l.unit === "bool" ? "" : s.risk.notComputable)}</span>;
  }
  return <Meter used={l.used} limit={l.value} label={`${l.check} ${l.key}`} cells={20} caption={`${limitText(l.used, l.unit)} / ${limitText(l.value, l.unit)}`} />;
}

const columns: Column<RiskLimit>[] = [
  {
    key: "name",
    label: "pemeriksaan",
    primary: true,
    render: (l) => (
      <span>
        <span className="text-pri">{padCheck(l.check)}</span> {checkName(l.check) || l.key}
      </span>
    ),
  },
  { key: "key", label: "kunci config", render: (l) => <span className="text-muted">{l.key}</span> },
  { key: "value", label: "batas", num: true, render: (l) => <span className="text-bright">{limitText(l.value, l.unit)}</span> },
  { key: "used", label: s.risk.usage, render: (l) => <Usage l={l} /> },
];

const killColumns: Column<KillEvent>[] = [
  { key: "at", label: "waktu", render: (k) => <time dateTime={k.at} className="text-muted">{fmtDateTime(k.at, true)}</time> },
  {
    key: "action",
    label: "aksi",
    primary: true,
    render: (k) => (k.action === "on" ? <span className="tag tag-danger">[{k.mode.toUpperCase()} ON]</span> : <span className="tag tag-ok">[{k.mode.toUpperCase()} OFF]</span>),
  },
  { key: "scope", label: "cakupan", render: (k) => (k.scope === "global" ? s.risk.global : `${s.risk.venue} ${k.venue ?? "?"}`) },
  { key: "trigger", label: "pemicu", render: (k) => <span className={/^R\d+$/.test(k.trigger) ? "text-pri" : ""}>{k.trigger}{/^R\d+$/.test(k.trigger) ? ` ${checkName(k.trigger)}` : ""}</span> },
  { key: "actor", label: "aktor", render: (k) => <span className="text-muted">{k.actor}</span> },
];

function KillHistory({ profile }: { profile: string }) {
  const q = useKillHistory(profile);
  const badCursor = useBadCursorReset(qk.kill(profile), q.error);
  const rows = q.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <Pane title={s.risk.killHistory} id="kill-history">
      {q.isPending ? <Skeleton lines={3} width={60} /> : null}
      {badCursor ? <p className="m-0 text-info">{s.errors.badCursor}</p> : null}
      {q.error && !q.data && !badCursor ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}
      {q.data && rows.length === 0 ? <Empty>{s.risk.killHistoryEmpty}</Empty> : null}
      {rows.length > 0 ? <Table caption={s.risk.killHistory} columns={killColumns} rows={rows} rowKey={(k) => k.id} /> : null}
      <LoadMore loaded={rows.length} total={rows.length} hasMore={!!q.hasNextPage} busy={q.isFetchingNextPage} onMore={() => void q.fetchNextPage()} filtered={false} />
    </Pane>
  );
}

function Risk({ profile }: { profile: string }) {
  const { pollS } = useCurrentProfile();
  const ov = useOverview(profile, pollS);
  const risk = useRisk(profile);
  const kill = ov.data?.data.kill_switch;
  const venues = kill ? Object.entries(kill.venues) : [];
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <h1 className="m-0 flex items-center gap-1 text-[1em] font-normal text-muted">
        <span className="font-bold text-pri">{s.risk.title}</span> <span aria-hidden="true">›</span> <span className="text-bright">{profile}</span>
        <ModeBadge mode={ov.data?.data.mode} />
      </h1>
      <div className="grid gap-x-2 gap-y-[0.25lh] lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <Pane title={s.risk.killStatus} id="kill" active={kill?.active}>
          <QueryView query={ov} lines={2}>
            {({ data }) => (
              <div>
                <dl className="kv m-0 [&_dd]:text-left">
                  <dt>{s.risk.global}</dt>
                  <dd>{data.kill_switch.global ? <span className="tag tag-danger">[{data.kill_switch.global.toUpperCase()}]</span> : <Tag kind="off" label="OFF" />}</dd>
                  {data.venues.map((v) => (
                    <div key={v.name} className="contents">
                      <dt>
                        {s.risk.venue} {v.name}
                      </dt>
                      <dd>{data.kill_switch.venues[v.name] ? <span className="tag tag-danger">[{data.kill_switch.venues[v.name]?.toUpperCase()}]</span> : <Tag kind="off" label="OFF" />}</dd>
                    </div>
                  ))}
                  {venues
                    .filter(([name]) => !data.venues.some((v) => v.name === name))
                    .map(([name, level]) => (
                      <div key={name} className="contents">
                        <dt>
                          {s.risk.venue} {name}
                        </dt>
                        <dd>
                          <span className="tag tag-danger">[{level.toUpperCase()}]</span>
                        </dd>
                      </div>
                    ))}
                </dl>
                {!data.kill_switch.active ? <p className="m-0 mt-[0.25lh] text-muted">{s.risk.killOff}</p> : null}
              </div>
            )}
          </QueryView>
        </Pane>
        <Pane title={s.risk.allowlist} id="allowlist">
          <QueryView query={risk} lines={2}>
            {({ data }) => {
              const entries = Object.entries(data.allowlist);
              if (entries.length === 0) return <Empty>{s.risk.allowlistEmpty}</Empty>;
              return (
                <dl className="kv m-0 [&_dd]:text-left">
                  {entries.map(([venue, symbols]) => (
                    <div key={venue} className="contents">
                      <dt>{venue}</dt>
                      <dd className="text-bright">{symbols.length ? symbols.join("  ") : <span className="text-muted">-</span>}</dd>
                    </div>
                  ))}
                </dl>
              );
            }}
          </QueryView>
        </Pane>
      </div>
      <KillHistory profile={profile} />
      <Pane title={s.risk.limits} id="limits" aside={risk.data?.data.config_hash ? <span>{s.risk.configHash} {risk.data.data.config_hash}</span> : null}>
        <QueryView query={risk} lines={6} isEmpty={(r) => r.data.limits.length === 0} empty={s.risk.limitsEmpty}>
          {({ data }) => <Table caption={s.risk.limits} columns={columns} rows={data.limits} rowKey={(l) => `${l.check}-${l.key}`} />}
        </QueryView>
      </Pane>
    </div>
  );
}

export default function RiskView() {
  const { current } = useCurrentProfile();
  if (!current) return <Empty>{s.overview.noProfiles}</Empty>;
  return <Risk key={current} profile={current} />;
}
