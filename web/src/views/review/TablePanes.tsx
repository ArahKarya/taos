import type { ReviewStrategy, ReviewTrade } from "../../api/typesReview";
import { rev } from "../../i18n/review";
import { fmtNum, fmtPct } from "../../lib/decimal";
import { holdText, rLabel, reasonLabel } from "../../lib/review";
import { fmtDateTime } from "../../lib/time";
import { Pane } from "../../ui/Pane";
import { Signed } from "../../ui/Signed";

export function StrategyPane({ rows }: { rows: readonly ReviewStrategy[] }) {
  return (
    <Pane title={rev.perStrategy} id="rev-strategies" className="mon-s2">
      <div className="term-scroll">
        <table className="tbl">
          <caption className="sr-only">{rev.perStrategy}</caption>
          <thead>
            <tr>
              <th>{rev.colStrategy}</th>
              <th className="num">{rev.colTrades}</th>
              <th className="num">{rev.colWin}</th>
              <th className="num">{rev.colPnl}</th>
              <th className="num">{rev.colExpectancy}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.name} data-testid="rev-strategy">
                <td className="text-bright">{r.name === "-" ? rev.noStrategy : r.name}</td>
                <td className="num">{r.count}</td>
                <td className="num">{fmtPct(r.win_rate_pct, 0)}</td>
                <td className="num">
                  <Signed value={r.total_pnl} glyph={false} />
                </td>
                <td className="num">
                  <Signed value={r.expectancy} glyph={false} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Pane>
  );
}

export function TradesPane({ rows }: { rows: readonly ReviewTrade[] }) {
  return (
    <Pane title={rev.trades} id="rev-trades" className="mon-s4">
      <div className="term-scroll">
        <table className="tbl tbl-stack">
          <caption className="sr-only">{rev.trades}</caption>
          <thead>
            <tr>
              <th>{rev.colSymbol}</th>
              <th>{rev.colStrategy}</th>
              <th className="num">{rev.colEntry}</th>
              <th className="num">{rev.colExit}</th>
              <th className="num">{rev.colPnl}</th>
              <th className="num">{rev.colR}</th>
              <th className="num">{rev.colHold}</th>
              <th>{rev.colReason}</th>
              <th>{rev.closedAt}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((t) => (
              <tr key={t.id} data-testid="rev-trade">
                <td data-primary>
                  <span className={t.side === "long" ? "up" : "down"}>{t.side}</span> <span className="text-bright">{t.symbol}</span>
                </td>
                <td data-label={rev.colStrategy} className="text-muted">{t.strategy ?? rev.noStrategy}</td>
                <td data-label={rev.colEntry} className="num">{fmtNum(t.entry_price)}</td>
                <td data-label={rev.colExit} className="num">{fmtNum(t.exit_price)}</td>
                <td data-label={rev.colPnl} className="num">
                  <Signed value={t.pnl} />
                </td>
                <td data-label={rev.colR} className="num">{rLabel(t.r_multiple)}</td>
                <td data-label={rev.colHold} className="num">{holdText(t.hold_s)}</td>
                <td data-label={rev.colReason}>{reasonLabel(t.exit_reason)}</td>
                <td data-label={rev.closedAt} className="text-muted">{fmtDateTime(t.closed_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Pane>
  );
}
