import Big from "big.js";
import { useState } from "react";
import { useLlmCosts } from "../../api/queries";
import type { LlmCosts, Range } from "../../api/types";
import { s } from "../../i18n";
import { fmtUsdSmall, toBig, widthPct } from "../../lib/decimal";
import { Segmented } from "../../ui/FilterInput";
import { blocks, Meter } from "../../ui/Meter";
import { Pane } from "../../ui/Pane";
import { QueryView } from "../../ui/States";

const BAR_CELLS = 24;

/** Horizontal block bars, one line per WIB day, scaled to the most expensive day. */
export function dayBars(byDay: LlmCosts["by_day"]): { day: string; bar: string; cost: string; calls: number }[] {
  const max = byDay.reduce((m, d) => {
    const v = toBig(d.cost_usd);
    return v && v.gt(m) ? v : m;
  }, new Big(0));
  return byDay.map((d) => {
    const v = toBig(d.cost_usd) ?? new Big(0);
    const pct = max.eq(0) ? 0 : widthPct(v.div(max).times(100));
    const b = blocks(pct, BAR_CELLS);
    return { day: d.day.slice(5), bar: b.full + b.empty, cost: fmtUsdSmall(d.cost_usd), calls: d.calls };
  });
}

function Costs({ data }: { data: LlmCosts }) {
  const bars = dayBars(data.by_day);
  return (
    <div className="flex flex-col gap-[0.5lh]">
      <dl className="kv m-0 [&_dd]:text-left">
        <dt>{s.system.budgetToday}</dt>
        <dd>
          <Meter used={data.spent_today_usd} limit={data.budget_today_usd} label={s.system.budgetToday} cells={20} caption={`${fmtUsdSmall(data.spent_today_usd)} / ${fmtUsdSmall(data.budget_today_usd)} USD`} />
        </dd>
        <dt>{s.system.total}</dt>
        <dd>
          <span className="text-bright">{fmtUsdSmall(data.total_usd)} USD</span> <span className="text-muted">· {data.calls} {s.system.calls}</span>
        </dd>
      </dl>
      <figure className="m-0">
        <figcaption className="text-muted">── USD / hari (WIB)</figcaption>
        <ol className="m-0 list-none p-0">
          {bars.map((b) => (
            <li key={b.day} className="flex gap-x-1 whitespace-nowrap">
              <span className="text-muted">{b.day}</span>
              <span className="overflow-hidden whitespace-pre text-pri" aria-hidden="true">
                {b.bar.replace(/░/g, " ")}
              </span>
              <span className="text-bright">{b.cost}</span>
              <span className="text-muted max-sm:hidden">{b.calls}x</span>
            </li>
          ))}
        </ol>
      </figure>
      <div className="grid gap-x-3 sm:grid-cols-2">
        <div>
          <div className="text-muted">── {s.system.byModel}</div>
          {data.by_model.map((m) => (
            <div key={m.model} className="flex justify-between gap-x-2">
              <span className="truncate">{m.model}</span>
              <span className="text-bright">{fmtUsdSmall(m.cost_usd)}</span>
            </div>
          ))}
        </div>
        <div>
          <div className="text-muted">── {s.system.byTask}</div>
          {data.by_task.map((t) => (
            <div key={t.task} className="flex justify-between gap-x-2">
              <span className="truncate">{t.task}</span>
              <span className="text-bright">{fmtUsdSmall(t.cost_usd)}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

export function LlmPane({ profile }: { profile: string }) {
  const [range, setRange] = useState<Range>("7d");
  const q = useLlmCosts(profile, range);
  return (
    <Pane title={s.system.llmCost} id="llm">
      <div className="mb-[0.25lh]">
        <Segmented
          label={s.system.llmCost}
          value={range}
          onChange={setRange}
          options={[
            { value: "1d", label: "1 hari" },
            { value: "7d", label: "7 hari" },
            { value: "30d", label: "30 hari" },
          ]}
        />
      </div>
      <QueryView query={q} lines={6} isEmpty={(r) => r.data.calls === 0 && r.data.by_day.length === 0} empty={s.system.llmEmpty}>
        {({ data }) => <Costs data={data} />}
      </QueryView>
    </Pane>
  );
}
