import type { ReactNode } from "react";
import { useAutopilot } from "../api/queriesA1";
import type { Overview } from "../api/types";
import { stateWord } from "../i18n/a1";
import { fmt, s } from "../i18n";
import { term } from "../i18n/term";
import { fmtAmount, fmtPrice } from "../lib/decimal";
import { QUOTE_STALE_S, reconHealth } from "../lib/health";
import { Signed } from "../ui/Signed";
import { pickQuote } from "../views/overview/MarketPanel";

function Item({ label, children, testId }: { label: string; children: ReactNode; testId?: string }) {
  return (
    <span className="whitespace-nowrap" data-testid={testId}>
      <span className="text-muted">{label}</span> {children}
    </span>
  );
}

function AutopilotItem({ profile }: { profile: string }) {
  const ap = useAutopilot(profile).data?.data;
  const cls = ap?.state === "on" ? "text-pri" : ap?.state === "halted" ? "text-loss" : "text-muted";
  return (
    <Item label={term.ticker.autopilot} testId="ticker-autopilot">
      <span className={`font-bold ${cls}`}>{ap ? stateWord(ap.state) : "-"}</span>
      {ap?.dev_mode ? <span className="text-pri"> · {term.ticker.dev}</span> : null}
    </Item>
  );
}

/**
 * The ticker strip under the header: price, equity, PnL today, kill switch, autopilot, LLM calls
 * and reconciliation of the current profile, all straight from the overview / autopilot reads.
 * It scrolls sideways inside itself on a narrow screen, never the page.
 */
export function Ticker({ ov, kill }: { ov: Overview | undefined; kill: ReactNode }) {
  const quote = ov?.market_data.available ? pickQuote(ov.market_data.quotes) : null;
  const recon = ov ? reconHealth(ov.reconciliation) : null;
  return (
    <div role="region" aria-label={term.ticker.aria} tabIndex={0} className="term-ticker focus-inset" data-testid="ticker">
      {quote ? (
        <Item label={quote.symbol} testId="ticker-quote">
          <span className={`font-bold ${quote.age_s !== null && quote.age_s > QUOTE_STALE_S ? "text-warn" : "text-bright"}`}>{fmtPrice(quote.last, quote.symbol)}</span>
        </Item>
      ) : null}
      <Item label={term.ticker.equity} testId="ticker-equity">
        <span className="font-bold text-bright">{ov ? `${fmtAmount(ov.equity.value, ov.base_currency)} ${ov.base_currency}` : "-"}</span>
      </Item>
      <Item label={term.ticker.pnlToday} testId="ticker-pnl">
        {ov?.equity.pnl_today ? <Signed value={ov.equity.pnl_today} className="font-bold" /> : <span className="text-muted">-</span>}
      </Item>
      {kill}
      {ov ? <AutopilotItem profile={ov.profile} /> : null}
      <Item label={term.ticker.llm} testId="ticker-llm">
        <span className="font-bold text-bright">{ov?.llm.calls_today === undefined ? "-" : fmt(term.ticker.calls, { n: ov.llm.calls_today })}</span>
      </Item>
      <Item label={term.ticker.recon} testId="ticker-recon">
        {recon ? <span className={`font-bold ${recon.tag === "ok" ? "text-profit" : recon.tag === "warn" ? "text-warn" : recon.tag === "fail" ? "text-loss" : "text-muted"}`}>{recon.tag === "ok" ? "OK" : recon.text}</span> : "-"}
      </Item>
      <Item label={term.ticker.daemon} testId="ticker-daemon">
        {ov ? ov.daemon.running ? <span className="text-profit">● {s.status.up}</span> : <span className="tag tag-fail">[{s.status.down.toUpperCase()}]</span> : "-"}
      </Item>
    </div>
  );
}
