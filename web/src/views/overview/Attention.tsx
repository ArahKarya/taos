import type { UseQueryResult } from "@tanstack/react-query";
import type { Result } from "../../api/client";
import type { Alert, Overview } from "../../api/types";
import { s } from "../../i18n";
import { alertText } from "../../lib/alerts";
import { severityRank, severityTag } from "../../lib/health";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, Skeleton } from "../../ui/States";
import { Tag } from "../../ui/Tag";

interface Row {
  profile: string;
  alert: Alert;
}

export function collectAlerts(profiles: readonly string[], results: readonly UseQueryResult<Result<Overview>>[]): Row[] {
  const rows: Row[] = [];
  results.forEach((r, i) => {
    for (const alert of r.data?.data.alerts ?? []) rows.push({ profile: profiles[i] ?? "", alert });
  });
  return rows.sort((a, b) => severityRank(a.alert.severity) - severityRank(b.alert.severity));
}

/** The focal point of the overview: everything that needs the operator, worst first, across profiles. */
export function Attention({ profiles, results, server = [] }: { profiles: readonly string[]; results: readonly UseQueryResult<Result<Overview>>[]; server?: readonly Alert[] }) {
  const rows = [...server.map((alert) => ({ profile: "dashboard", alert })), ...collectAlerts(profiles, results)].sort(
    (a, b) => severityRank(a.alert.severity) - severityRank(b.alert.severity),
  );
  const pending = results.some((r) => r.isPending);
  const failed = results.filter((r) => r.error);
  const crit = rows.filter((r) => r.alert.severity === "critical").length;
  return (
    <Pane
      title={s.overview.attention}
      id="attention"
      active={crit > 0}
      aside={rows.length ? <span className={crit ? "text-loss font-bold" : "text-warn"}>{rows.length}</span> : null}
    >
      {pending && rows.length === 0 ? <Skeleton lines={2} /> : null}
      {!pending && rows.length === 0 && failed.length === 0 ? <Empty>{s.overview.attentionEmpty}</Empty> : null}
      {rows.length > 0 ? (
        <ul className="m-0 list-none p-0">
          {rows.map(({ profile, alert }, i) => (
            <li key={`${profile}-${alert.code}-${alert.venue ?? ""}-${alert.symbol ?? ""}-${i}`} className="grid grid-cols-[6ch_minmax(0,1fr)] items-start gap-x-1">
              <Tag kind={severityTag(alert.severity)} />
              <span className="flex flex-wrap gap-x-1">
                <span className="text-pri">{profile}</span>
                <span className="min-w-0 flex-1 text-bright">{alertText(alert)}</span>
                <span className="text-muted max-sm:hidden">{alert.code}</span>
              </span>
            </li>
          ))}
        </ul>
      ) : null}
      {failed.map((r, i) => (
        <ErrorState key={i} error={r.error} onRetry={() => void r.refetch()} />
      ))}
    </Pane>
  );
}
