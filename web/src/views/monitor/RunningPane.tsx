import type { ActivityEvent } from "../../api/typesMonitor";
import { fmt } from "../../i18n";
import { mon } from "../../i18n/monitor";
import { averageMs, elapsedMs, fmtDuration } from "../../lib/monitor";
import { fmtClock } from "../../lib/time";
import { Empty } from "../../ui/States";
import { Pane } from "../../ui/Pane";
import { Bar, KindLabel } from "./bits";

interface CardText {
  title: string;
  sub: string;
  note: string;
  /** Bar fill 0..100, or null when nothing honest can be shown. */
  pct: number | null;
}

const str = (v: unknown) => (v === undefined || v === null ? "" : String(v));
const num = (v: unknown) => (typeof v === "number" ? v.toLocaleString("id-ID") : str(v));
const dot = (...p: string[]) => p.filter(Boolean).join(" · ");

function llmCard(e: ActivityEvent, events: readonly ActivityEvent[], ms: number): CardText {
  const avg = averageMs(events, "llm", e.name);
  return {
    title: e.name,
    sub: dot(str(e.attrs.model), fmt(mon.promptTokens, { n: num(e.attrs.prompt_tokens) })),
    note: avg ? fmt(mon.avg, { t: fmtDuration(avg.ms), n: avg.n }) : "",
    pct: avg ? (ms / (avg.ms * 2)) * 100 : null,
  };
}

function cardText(e: ActivityEvent, events: readonly ActivityEvent[], ms: number): CardText {
  const a = e.attrs;
  if (e.kind === "llm") return llmCard(e, events, ms);
  if (e.kind === "backtest") {
    const limit = typeof a.limit_s === "number" ? a.limit_s * 1000 : null;
    return { title: dot(e.name, str(a.mode)), sub: dot(str(a.job), limit ? fmt(mon.limit, { t: fmtDuration(limit) }) : ""), note: mon.noProgress, pct: limit ? (ms / limit) * 100 : null };
  }
  if (e.kind === "autopilot") return { title: dot(mon.stage[e.name] ?? e.name, str(a.cycle)), sub: fmt(mon.cycleStep, { i: num(a.stage) }), note: "", pct: null };
  return { title: e.name, sub: dot(str(a.symbol), str(a.timeframe), str(a.side), str(a.qty), str(a.venue), str(a.slot)), note: "", pct: null };
}

function Card({ e, events, now }: { e: ActivityEvent; events: readonly ActivityEvent[]; now: number }) {
  const ms = elapsedMs(e, now);
  const t = cardText(e, events, ms);
  const timer = e.kind === "llm" ? fmt(mon.thinking, { t: fmtDuration(ms) }) : fmt(mon.elapsed, { t: fmtDuration(ms) });
  return (
    <li className="mon-card" data-testid="running-card" data-kind={e.kind}>
      <div className="flex flex-wrap items-baseline justify-between gap-x-1">
        <KindLabel kind={e.kind} />
        <span className="font-bold text-pri" aria-live="off">
          {timer}
        </span>
      </div>
      <div className="truncate font-bold text-bright">{t.title}</div>
      {t.sub ? <div className="truncate text-muted">{t.sub}</div> : null}
      {t.pct !== null ? <Bar pct={t.pct} /> : null}
      <div className="text-muted">
        {fmt("{at} WIB", { at: fmtClock(e.at) })}
        {t.note ? ` · ${t.note}` : ""}
      </div>
    </li>
  );
}

export function RunningPane({ running, events, now }: { running: readonly ActivityEvent[]; events: readonly ActivityEvent[]; now: number }) {
  return (
    <Pane title={mon.running} id="mon-running" className="mon-s4" aside={<span>{fmt(mon.runningCount, { n: running.length })}</span>}>
      {running.length === 0 ? (
        <Empty>{mon.idle}</Empty>
      ) : (
        <ul className="mon-cards m-0 list-none p-0">
          {[...running].reverse().map((e) => (
            <Card key={e.span} e={e} events={events} now={now} />
          ))}
        </ul>
      )}
    </Pane>
  );
}
