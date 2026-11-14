import { useLlmCosts } from "../../api/queries";
import type { LlmCosts, Overview } from "../../api/types";
import type { PanelDef } from "../../app/terminal";
import { fmt, s } from "../../i18n";
import { term } from "../../i18n/term";
import { fmtTokens, fmtUsdSmall } from "../../lib/decimal";
import { Meter } from "../../ui/Meter";
import { Row, TermPanel } from "./TermPanel";

/** The model with the most calls today (from `/llm-costs?range=1d`); null when none. */
export function mainModel(costs: LlmCosts | undefined): string | null {
  const rows = [...(costs?.by_model ?? [])].sort((a, b) => b.calls - a.calls);
  return rows[0]?.model ?? null;
}

export function LlmPanel({ panel, ov }: { panel: PanelDef; ov: Overview }) {
  const llm = ov.llm;
  const model = mainModel(useLlmCosts(ov.profile, "1d").data?.data);
  const caption = `${fmtUsdSmall(llm.spent_today_usd)} / ${fmtUsdSmall(llm.budget_today_usd)} USD`;
  return (
    <TermPanel panel={panel}>
      <dl className="term-rows">
        <Row label={term.llm.budget}>{caption}</Row>
      </dl>
      <Meter used={llm.spent_today_usd} limit={llm.budget_today_usd} label={s.overview.llm} cells={20} />
      {llm.calls_today === undefined ? (
        <p className="m-0 text-muted">{term.llm.oldDaemon}</p>
      ) : (
        <dl className="term-rows" data-testid="llm-tokens">
          <Row label={term.llm.tokensIn}>
            <span className="font-bold text-bright">{fmtTokens(llm.input_tokens_today)}</span>
          </Row>
          <Row label={term.llm.tokensOut}>
            <span className="font-bold text-bright">{fmtTokens(llm.output_tokens_today)}</span>
          </Row>
          <Row label={term.llm.calls}>
            <span className="font-bold text-bright">{fmtTokens(llm.calls_today)}</span>
          </Row>
        </dl>
      )}
      {llm.unpriced_calls_today > 0 ? <p className="m-0 text-warn">{fmt(s.overview.unpriced, { n: llm.unpriced_calls_today })}</p> : null}
      {model ? <p className="m-0 text-muted [overflow-wrap:anywhere]">{fmt(term.llm.model, { model })}</p> : null}
    </TermPanel>
  );
}
