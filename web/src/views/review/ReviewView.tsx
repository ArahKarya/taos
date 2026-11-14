import { useTradeReview } from "../../api/queriesReview";
import { useCurrentProfile } from "../../app/profile";
import { rev } from "../../i18n/review";
import { Empty, ErrorState, Skeleton } from "../../ui/States";
import { ViewTitle } from "../../ui/ViewTitle";
import { SummaryPane } from "./SummaryPane";
import { StrategyPane, TradesPane } from "./TablePanes";

function Review({ profile }: { profile: string }) {
  const query = useTradeReview(profile);
  const review = query.data?.data;
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <ViewTitle title={rev.titleReview} crumbs={[profile]} />
      {query.isPending ? <Skeleton lines={6} /> : null}
      {query.error ? <ErrorState error={query.error} onRetry={() => void query.refetch()} /> : null}
      {review && review.count === 0 ? <Empty>{rev.empty}</Empty> : null}
      {review && review.count > 0 ? (
        <div className="mon-grid">
          <SummaryPane count={review.count} summary={review.summary} />
          <StrategyPane rows={review.by_strategy} />
          <TradesPane rows={review.trades} />
        </div>
      ) : null}
      <p className="m-0 text-muted" data-testid="rev-readonly">
        {rev.readOnly}
      </p>
    </div>
  );
}

/** REV: closed-trade review of one profile. Read-only; never offers an action. */
export default function ReviewView() {
  const { current } = useCurrentProfile();
  if (!current) return <ViewTitle title={rev.titleReview} />;
  return <Review key={current} profile={current} />;
}
