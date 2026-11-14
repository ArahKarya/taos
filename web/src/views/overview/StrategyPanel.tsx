import { Link } from "react-router";
import { useStrategies } from "../../api/queries";
import { useStrategySignificance } from "../../api/queriesQ1";
import type { Strategy } from "../../api/types";
import type { PanelDef } from "../../app/terminal";
import { s } from "../../i18n";
import { sigLabel } from "../../i18n/q1";
import { u2 } from "../../i18n/u2";
import { term } from "../../i18n/term";
import { fmtClock } from "../../lib/time";
import { QueryView } from "../../ui/States";
import { StatusTag, strategyHref } from "../strategies/bits";
import { TermPanel } from "./TermPanel";

const t = term.strategi;
/** A dense overview row set; the full list (and load errors) lives on Strategi. */
const MAX_ROWS = 8;

const SIG_CLASS: Record<string, string> = { strong: "text-profit", suggestive: "text-fg", random_like: "text-loss", insufficient: "text-muted" };

/** Q1 edge of the recent window (falls back to all trades); "-" when the read fails or is absent. */
function Edge({ profile, name }: { profile: string; name: string }) {
  const q = useStrategySignificance(profile, name);
  const sig = q.data?.data.recent ?? q.data?.data.all ?? null;
  if (!sig) return <span className="text-muted">{t.none}</span>;
  return <span className={SIG_CLASS[sig.status] ?? "text-fg"}>{sigLabel(sig.status)}</span>;
}

function LastSignal({ x }: { x: Strategy }) {
  const sig = x.last_signal;
  if (!sig) return <span className="text-muted">{t.none}</span>;
  const dirCls = sig.direction === "long" ? "up" : sig.direction === "short" ? "down" : "flat";
  return (
    <span>
      <time dateTime={sig.at} className="text-muted">
        {fmtClock(sig.at).slice(0, 5)}
      </time>{" "}
      <span className={dirCls}>{sig.direction}</span>
      {sig.decision ? <span className={sig.decision === "rejected" ? "text-loss" : "text-profit"}> {sig.decision === "rejected" ? s.trading.rejected : s.trading.approved}</span> : null}
    </span>
  );
}

function StrategyTable({ profile, rows }: { profile: string; rows: readonly Strategy[] }) {
  return (
    <div className="term-scroll" tabIndex={0} role="region" aria-label={t.caption}>
      <table className="tbl term-tbl">
        <caption className="sr-only">{t.caption}</caption>
        <thead>
          <tr>
            <th scope="col">{t.name}</th>
            <th scope="col">{t.tf}</th>
            <th scope="col">{t.status}</th>
            <th scope="col">{t.last}</th>
            <th scope="col">{t.edge}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((x) => (
            <tr key={x.name} data-testid="strategi-row">
              <td>
                <Link to={strategyHref(profile, x.name)} className={x.status === "active" ? "text-bright" : "text-fg"}>
                  {x.name}
                </Link>
              </td>
              <td>{x.timeframe}</td>
              <td>
                <StatusTag status={x.status} />
              </td>
              <td>
                <LastSignal x={x} />
              </td>
              <td>
                <Edge profile={profile} name={x.name} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Active strategies first, then by name, so the busy rows are always visible. */
export function sortStrategies(items: readonly Strategy[]): Strategy[] {
  return [...items].sort((a, b) => Number(b.status === "active") - Number(a.status === "active") || a.name.localeCompare(b.name));
}

export function StrategyPanel({ panel, profile }: { panel: PanelDef; profile: string }) {
  const q = useStrategies(profile);
  return (
    <TermPanel panel={panel}>
      <QueryView query={q} lines={3} isEmpty={(d) => d.items.length === 0} empty={u2.strategies.listEmpty}>
        {(d) => <StrategyTable profile={profile} rows={sortStrategies(d.items).slice(0, MAX_ROWS)} />}
      </QueryView>
    </TermPanel>
  );
}
