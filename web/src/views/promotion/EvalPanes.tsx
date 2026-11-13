import { useId, useState } from "react";
import type { Promotion, StrategyEval } from "../../api/typesU5";
import { fmt } from "../../i18n";
import { u5 } from "../../i18n/u5";
import { promotionWarningText, q1 } from "../../i18n/q1";
import { parseSignificance } from "../../lib/significance";
import { SigChip } from "../q1/Significance";
import { fmtNum } from "../../lib/decimal";
import { profileNameOk } from "../../lib/promotion";
import { fmtDateTime } from "../../lib/time";
import { Pane } from "../../ui/Pane";
import { Empty } from "../../ui/States";
import { Table, type Column } from "../../ui/Table";

export interface EvalOptions {
  paper: string;
  script: string;
  baselines: boolean;
}

/** `--paper`, `--script-profile`, `--baselines`: applied only on submit, names checked first. */
export function OptionsPane({ value, onApply }: { value: EvalOptions; onApply: (v: EvalOptions) => void }) {
  const [draft, setDraft] = useState(value);
  const ids = { paper: useId(), script: useId(), base: useId(), err: useId() };
  const bad = !profileNameOk(draft.paper) || !profileNameOk(draft.script);
  return (
    <Pane title={u5.pane.options} id="promo-options">
      <form
        className="promo-options"
        onSubmit={(e) => {
          e.preventDefault();
          if (!bad) onApply({ ...draft, paper: draft.paper.trim(), script: draft.script.trim() });
        }}
      >
        <label htmlFor={ids.paper} className="text-muted">
          {u5.options.paper}
        </label>
        <input id={ids.paper} className="tui-input" value={draft.paper} onChange={(e) => setDraft({ ...draft, paper: e.target.value.trim() })} autoComplete="off" spellCheck={false} aria-describedby={ids.err} aria-invalid={!profileNameOk(draft.paper)} />
        <label htmlFor={ids.script} className="text-muted">
          {u5.options.script}
        </label>
        <input id={ids.script} className="tui-input" value={draft.script} onChange={(e) => setDraft({ ...draft, script: e.target.value.trim() })} autoComplete="off" spellCheck={false} aria-describedby={ids.err} aria-invalid={!profileNameOk(draft.script)} />
        <label htmlFor={ids.base} className="promo-check-label col-span-full">
          <input id={ids.base} type="checkbox" checked={draft.baselines} onChange={(e) => setDraft({ ...draft, baselines: e.target.checked })} /> {u5.options.baselines}
        </label>
        <p id={ids.err} className={`col-span-full m-0 ${bad ? "text-warn" : "text-muted"}`}>
          {bad ? u5.options.badName : u5.options.note}
        </p>
        <div className="col-span-full">
          <button type="submit" className="btn" disabled={bad}>
            {u5.options.apply}
          </button>
        </div>
      </form>
    </Pane>
  );
}

export function ComparisonPane({ c }: { c: Promotion["comparison"] }) {
  const t = u5.comparison;
  return (
    <Pane title={u5.pane.comparison} id="promo-comparison" aside={c ? <span>{c.paper_profile}</span> : null}>
      {!c ? (
        <Empty>{t.none}</Empty>
      ) : (
        <dl className="kv m-0 [&_dd]:text-left">
          <dt>{t.matched}</dt>
          <dd className="text-bright">{c.matched}</dd>
          <dt>{t.agree}</dt>
          <dd>
            {c.agree}/{c.matched} {c.agreement_pct !== null ? <span className="text-muted">({fmtNum(c.agreement_pct)}%)</span> : null}
          </dd>
          <dt>{t.disagreements}</dt>
          <dd className={c.disagreements > 0 ? "text-warn" : ""}>{c.disagreements}</dd>
          <dt>{t.onlyProfile}</dt>
          <dd>{c.only_profile}</dd>
          <dt>{t.onlyPaper}</dt>
          <dd>{c.only_paper}</dd>
        </dl>
      )}
    </Pane>
  );
}

const pct = (v: string | null | undefined) => (v === null || v === undefined ? "-" : `${fmtNum(v)}%`);
const cols = u5.evaluation.cols;

/** The server sends the journal windows `{all, recent, ...}`; older shapes sent one test. */
export function evalSignificance(x: StrategyEval) {
  const raw = x.significance;
  if (raw && typeof raw === "object" && "all" in raw) return parseSignificance(raw.all);
  return parseSignificance(raw);
}

function EdgeCell({ x }: { x: StrategyEval }) {
  const sig = evalSignificance(x);
  return sig ? (
    <span title={`${q1.keys.pAdj} ${sig.p_adjusted ?? "-"} · ${sig.episodes} episode`}>
      <SigChip status={sig.status} />
    </span>
  ) : (
    "-"
  );
}

/** `warning` (one string) plus `warnings` (newer servers), each shown once. */
export function strategyWarnings(x: StrategyEval): string[] {
  const all = [x.warning, x.significance_warning, ...(Array.isArray(x.warnings) ? x.warnings : [])].filter((w): w is string => typeof w === "string" && w.trim() !== "");
  return [...new Set(all)];
}

const columns: Column<StrategyEval>[] = [
  { key: "name", label: cols.name, primary: true, render: (x) => <span className="text-bright">{x.name}</span> },
  { key: "ret", label: cols.ret, num: true, render: (x) => pct(x.net_return_pct) },
  { key: "script", label: cols.script, num: true, empty: (x) => x.script === null, render: (x) => pct(x.script?.net_return_pct) },
  { key: "bh", label: cols.bh, num: true, empty: (x) => x.buy_and_hold_pct === null, render: (x) => pct(x.buy_and_hold_pct) },
  { key: "dd", label: cols.dd, num: true, render: (x) => pct(x.max_drawdown_pct) },
  { key: "sharpe", label: cols.sharpe, num: true, render: (x) => (x.sharpe === null ? "-" : fmtNum(x.sharpe)) },
  { key: "trades", label: cols.trades, num: true, render: (x) => x.trades ?? "-" },
  { key: "edge", label: q1.promoCol, empty: (x) => evalSignificance(x) === null, render: (x) => <EdgeCell x={x} /> },
  { key: "cost", label: cols.cost, num: true, render: (x) => (x.llm_cost === null ? "-" : `${fmtNum(x.llm_cost)} USD`) },
];

export function EvaluationPane({ ev }: { ev: Promotion["evaluation"] }) {
  return (
    <Pane title={u5.pane.evaluation} id="promo-evaluation" aside={ev ? <span className="text-muted">{fmt(u5.evaluation.period, { since: fmtDateTime(ev.since), until: fmtDateTime(ev.until) })}</span> : null}>
      {!ev || ev.strategies.length === 0 ? (
        <Empty>{u5.evaluation.none}</Empty>
      ) : (
        <>
          <Table caption={u5.pane.evaluation} columns={columns} rows={ev.strategies} rowKey={(x) => x.name} />
          {ev.strategies.flatMap((x) => strategyWarnings(x).map((w) => ({ name: x.name, w }))).map(({ name, w }) => (
            <p key={`${name}:${w}`} className="m-0 text-warn [overflow-wrap:anywhere]" data-testid="strategy-warning">
              <span className="tag tag-warn">[WARN]</span> {promotionWarningText(w)}
            </p>
          ))}
          {ev.notes.map((n) => (
            <p key={n} className="m-0 text-muted">
              · {n}
            </p>
          ))}
          <p className="m-0 mt-[0.25lh] text-muted">{u5.evaluation.infoOnly}</p>
        </>
      )}
    </Pane>
  );
}
