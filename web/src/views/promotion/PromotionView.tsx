/**
 * Promosi mode (U5): `/sistem/<p>/promosi`. The daemon evaluates the same checklist the CLI uses
 * plus the web's own gates; the screen only shows it and offers the staged flow (promote →
 * cool-off → commit window → commit with profile AND mode typed), cancel, demote and history.
 */
import { useState } from "react";
import { Link } from "react-router";
import { useActor } from "../../actions/actor";
import { Identity } from "../../actions/Identity";
import { useOverview } from "../../api/queries";
import { usePromotion } from "../../api/queriesU5";
import type { Promotion } from "../../api/typesU5";
import { useCurrentProfile } from "../../app/profile";
import { s } from "../../i18n";
import { reasonText, u5 } from "../../i18n/u5";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, Skeleton } from "../../ui/States";
import { Tag } from "../../ui/Tag";
import { ViewTitle } from "../../ui/ViewTitle";
import { ComparisonPane, EvaluationPane, OptionsPane, type EvalOptions } from "./EvalPanes";
import { HistoryPane } from "./HistoryPane";
import { DemotePane, ModePane, NextPane, RestartNotice, WarningsPane } from "./ModePanes";
import { StagePane } from "./StagePane";

function NotEvaluated({ p }: { p: Promotion }) {
  return (
    <Pane title={u5.pane.checklist} id="promo-not-evaluated">
      <p className="m-0" data-testid="not-evaluated">
        <Tag kind="warn" label=" ?? " /> <span className="text-bright">{reasonText(p.reason)}</span>
      </p>
      {p.guidance ? <p className="m-0 [overflow-wrap:anywhere]">{p.guidance}</p> : null}
      <p className="m-0 text-muted">
        <code>taos profile promote --profile {p.profile}</code>
      </p>
    </Pane>
  );
}

function Body({ profile }: { profile: string }) {
  const [opts, setOpts] = useState<EvalOptions>({ paper: "", script: "", baselines: false });
  const q = usePromotion(profile, { paper: opts.paper || undefined, script: opts.script || undefined, baselines: opts.baselines });
  const actor = useActor(profile);
  const { pollS } = useCurrentProfile();
  const openPositions = useOverview(profile, pollS).data?.data.counts.open_positions ?? null;
  if (q.isPending) return <Skeleton lines={10} width={70} />;
  if (q.error || !q.data) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />;
  const p = q.data.data;
  return (
    <>
      <RestartNotice p={p} />
      <Identity actor={actor} />
      <div className="grid gap-x-2 gap-y-[0.25lh] lg:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
        <div className="flex min-w-0 flex-col gap-[0.25lh]">
          <ModePane p={p} />
          <StagePane p={p} receivedAt={q.dataUpdatedAt} actor={actor} />
          {p.evaluated ? <DemotePane p={p} actor={actor} openPositions={openPositions} /> : null}
          <OptionsPane value={opts} onApply={setOpts} />
        </div>
        <div className="flex min-w-0 flex-col gap-[0.25lh]">
          {p.evaluated ? <NextPane p={p} actor={actor} options={{ paper: opts.paper, script: opts.script }} /> : <NotEvaluated p={p} />}
          <WarningsPane warnings={p.warnings} />
          {p.evaluated ? <ComparisonPane c={p.comparison} /> : null}
        </div>
      </div>
      {p.evaluated ? <EvaluationPane ev={p.evaluation} /> : null}
      <HistoryPane profile={profile} />
    </>
  );
}

export default function PromotionView() {
  const { current } = useCurrentProfile();
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <ViewTitle
        title={u5.title}
        crumbs={current ? [current] : []}
        aside={current ? <Link to={`/sistem/${encodeURIComponent(current)}`} className="text-pri">{u5.back}</Link> : null}
      />
      {!current ? <Empty>{s.overview.noProfiles}</Empty> : <Body key={current} profile={current} />}
    </div>
  );
}
