import { fmt } from "../../i18n";
import { mon } from "../../i18n/monitor";
import { fmtDuration, type Cycle, type Stage } from "../../lib/monitor";
import { fmtClock } from "../../lib/time";
import { Empty } from "../../ui/States";
import { Pane } from "../../ui/Pane";

const GLYPH: Record<Stage["state"], string> = { done: "✓", running: "●", failed: "✗", waiting: "○", skipped: "–" };

function stageNote(st: Stage, now: number): string {
  if (st.state === "running" && st.startedAt) {
    const t = fmtDuration(now - Date.parse(st.startedAt));
    return st.name === "llm" ? fmt(mon.thinking, { t }) : fmt(mon.elapsed, { t });
  }
  const word = mon.stageState[st.state] ?? st.state;
  const status = st.status && st.status !== "ok" ? ` (${st.status})` : "";
  const took = st.durationMs !== null ? ` · ${fmtDuration(st.durationMs)}` : "";
  return `${word}${status}${took}`;
}

export function CyclePane({ cycle, now }: { cycle: Cycle | null; now: number }) {
  const title = cycle ? fmt(mon.cycleAt, { t: fmtClock(cycle.startedAt).slice(0, 5) }) : mon.cycle;
  return (
    <Pane title={title} id="mon-cycle" className="mon-s2" aside={cycle ? <span>{fmt(mon.cycleStep, { i: cycle.current })}</span> : null}>
      {cycle === null ? (
        <Empty>{mon.cycleNone}</Empty>
      ) : (
        <ol className="mon-stages m-0 list-none p-0" aria-label={title} data-cycle={cycle.id}>
          {cycle.stages.map((st) => (
            <li key={st.name} className="mon-stage" data-state={st.state} data-testid="cycle-stage" aria-current={st.state === "running" ? "step" : undefined}>
              <span className="font-bold">
                <span aria-hidden="true">{GLYPH[st.state]} </span>
                {(mon.stage[st.name] ?? st.name).toUpperCase()}
              </span>
              <span className="text-muted">{stageNote(st, now)}</span>
            </li>
          ))}
        </ol>
      )}
    </Pane>
  );
}
