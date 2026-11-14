import { useEffect } from "react";
import { useLocation } from "react-router";
import { useOverviews, useSession } from "../../api/queries";
import type { Overview } from "../../api/types";
import { useCurrentProfile } from "../../app/profile";
import { GRID_CLASS, PANELS, type PanelDef, type PanelId } from "../../app/terminal";
import { focusPanel } from "../../app/useTerminalNav";
import { s } from "../../i18n";
import { serverAlerts } from "../../lib/health";
import { Empty, ErrorState, Skeleton } from "../../ui/States";
import { AccountPanel, RiskPanel } from "./AccountRiskPanels";
import { Attention } from "./Attention";
import { AutopilotPanel } from "./AutopilotPanel";
import { LlmPanel } from "./LlmPanel";
import { MarketPanel } from "./MarketPanel";
import { StrategyPanel } from "./StrategyPanel";
import { TermPanel } from "./TermPanel";
import { DecisionPanel, OrderPanel } from "./TradePanels";

function Panel({ panel, ov }: { panel: PanelDef; ov: Overview }) {
  switch (panel.id) {
    case "akun":
      return <AccountPanel panel={panel} ov={ov} />;
    case "risiko":
      return <RiskPanel panel={panel} ov={ov} />;
    case "pasar":
      return <MarketPanel panel={panel} ov={ov} />;
    case "strategi":
      return <StrategyPanel panel={panel} profile={ov.profile} />;
    case "autopilot":
      return <AutopilotPanel panel={panel} profile={ov.profile} />;
    case "order":
      return <OrderPanel panel={panel} ov={ov} />;
    case "keputusan":
      return <DecisionPanel panel={panel} profile={ov.profile} />;
    case "llm":
      return <LlmPanel panel={panel} ov={ov} />;
  }
}

/** `#panel-risiko` (from the command bar or an F-key on another screen) focuses that panel. */
function useHashFocus(ready: boolean) {
  const { hash } = useLocation();
  useEffect(() => {
    const id = hash.replace(/^#panel-/, "");
    if (!ready || id === hash) return;
    if (PANELS.some((p) => p.id === id)) focusPanel(id as PanelId);
  }, [hash, ready]);
}

/**
 * Ringkasan: the alerts of every profile on top, then eight numbered panels of the selected
 * profile (switch with the profile tabs in the header). Panels keep their grid cell while loading,
 * so the grid never shows a hole.
 */
export function OverviewView() {
  const { all, current, pollS } = useCurrentProfile();
  const results = useOverviews(all, pollS);
  const server = serverAlerts(useSession().data?.data);
  const q = results[Math.max(0, all.indexOf(current ?? ""))];
  const ov = q?.data?.data;
  useHashFocus(!!ov);
  if (all.length === 0) return <Empty>{s.overview.noProfiles}</Empty>;
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <h1 className="sr-only">{s.overview.title}</h1>
      <Attention profiles={all} results={results} server={server} />
      <div className={`term-grid ${GRID_CLASS}`} data-testid="term-grid">
        {PANELS.map((panel) =>
          ov ? (
            <Panel key={panel.id} panel={panel} ov={ov} />
          ) : (
            <TermPanel key={panel.id} panel={panel}>
              {/* One error with retry, not eight: the other panels wait for the same read. */}
              {q?.error ? panel.n === 1 ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : <span className="text-muted">-</span> : <Skeleton lines={3} />}
            </TermPanel>
          ),
        )}
      </div>
    </div>
  );
}
