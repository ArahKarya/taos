import { useOverviews, useSession } from "../../api/queries";
import { serverAlerts } from "../../lib/health";
import { useCurrentProfile } from "../../app/profile";
import { s } from "../../i18n";
import { Empty } from "../../ui/States";
import { Activity } from "./Activity";
import { Attention } from "./Attention";
import { ProfileCard } from "./ProfileCard";

export function OverviewView() {
  const { all, pollS } = useCurrentProfile();
  const results = useOverviews(all, pollS);
  const server = serverAlerts(useSession().data?.data);
  if (all.length === 0) return <Empty>{s.overview.noProfiles}</Empty>;
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <h1 className="sr-only">{s.overview.title}</h1>
      <Attention profiles={all} results={results} server={server} />
      <div className={`grid gap-x-2 gap-y-[0.25lh] ${all.length > 1 ? "lg:grid-cols-2" : "lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]"}`}>
        {all.map((profile, i) => {
          const q = results[i];
          return q ? <ProfileCard key={profile} profile={profile} query={q} /> : null;
        })}
        {all.length === 1 ? <Activity profiles={all} /> : null}
      </div>
      {all.length > 1 ? <Activity profiles={all} /> : null}
    </div>
  );
}
