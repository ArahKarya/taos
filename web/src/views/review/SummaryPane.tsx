import type { ReviewExtreme, ReviewSummary } from "../../api/typesReview";
import { fmt } from "../../i18n";
import { rev } from "../../i18n/review";
import { fmtPct } from "../../lib/decimal";
import { holdText, rLabel, streakText } from "../../lib/review";
import { Pane } from "../../ui/Pane";
import { Signed } from "../../ui/Signed";

function Row({ label, testId, children }: { label: string; testId?: string; children: React.ReactNode }) {
  return (
    <div className="term-row" data-testid={testId}>
      <dt className="text-muted">{label}</dt>
      <dd className="m-0 min-w-0 text-right [overflow-wrap:anywhere]">{children}</dd>
    </div>
  );
}

function Extreme({ item }: { item: ReviewExtreme | null }) {
  if (!item) return <span className="text-muted">-</span>;
  return (
    <>
      <span className="text-muted">
        {item.symbol} {item.strategy ?? rev.noStrategy}{" "}
      </span>
      <Signed value={item.pnl} />
    </>
  );
}

/** Aggregates of the window: the numbers an operator asks first (win rate, expectancy, PF). */
export function SummaryPane({ count, summary }: { count: number; summary: ReviewSummary }) {
  const s = summary;
  return (
    <Pane title={rev.summary} id="rev-summary" className="mon-s2" aside={<span>{fmt(rev.summaryAside, { n: count })}</span>}>
      <dl className="term-rows m-0">
        <Row label={rev.record}>
          <span className="up">{s.wins}</span> / <span className="down">{s.losses}</span>
        </Row>
        <Row label={rev.winRate} testId="rev-winrate">
          <span className="text-bright">{fmtPct(s.win_rate_pct, 1)}</span>
        </Row>
        <Row label={rev.totalPnl}>
          <Signed value={s.total_pnl} />
        </Row>
        <Row label={rev.expectancy} testId="rev-expectancy">
          <Signed value={s.expectancy} />
        </Row>
        <Row label={rev.profitFactor} testId="rev-pf">
          {s.profit_factor === null ? <span className="text-muted">{rev.noLosses}</span> : <span className="text-bright">{Number(s.profit_factor).toFixed(2)}</span>}
        </Row>
        <Row label={rev.avgWin}>
          <Signed value={s.avg_win} />
        </Row>
        <Row label={rev.avgLoss}>
          <Signed value={s.avg_loss} />
        </Row>
        <Row label={rev.avgR}>{rLabel(s.avg_r)}</Row>
        <Row label={rev.avgHold}>{holdText(s.avg_hold_s)}</Row>
        <Row label={rev.worst} testId="rev-worst">
          <Extreme item={s.worst} />
        </Row>
        <Row label={rev.best}>
          <Extreme item={s.best} />
        </Row>
        <Row label={rev.streak} testId="rev-streak">
          <span className="text-bright">{streakText(s.current_streak)}</span>{" "}
          <span className="text-muted">({fmt(rev.streakMax, { w: s.max_win_streak, l: s.max_loss_streak })})</span>
        </Row>
      </dl>
    </Pane>
  );
}
