import type { ScheduleRow } from "../../api/typesMonitor";
import { mon } from "../../i18n/monitor";
import { untilText } from "../../lib/monitor";
import { fmtClock } from "../../lib/time";
import { Empty } from "../../ui/States";
import { Pane } from "../../ui/Pane";

export function SchedulePane({ rows, now }: { rows: readonly ScheduleRow[]; now: number }) {
  return (
    <Pane title={mon.schedule} id="mon-schedule" className="mon-s2" aside={<span>{mon.scheduleAside}</span>}>
      {rows.length === 0 ? (
        <Empty>{mon.scheduleEmpty}</Empty>
      ) : (
        <table className="tbl mon-schedule">
          <caption className="sr-only">{mon.schedule}</caption>
          <tbody>
            {rows.slice(0, 8).map((r) => (
              <tr key={r.name} data-testid="schedule-row">
                <td className="text-pri">{fmtClock(r.next_run_at)}</td>
                <td className="mon-wrap">
                  <span className="text-bright">{r.name}</span> <span className="text-muted">{r.schedule}</span>
                </td>
                <td className="num text-muted">{untilText(r.next_run_at, now)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Pane>
  );
}
