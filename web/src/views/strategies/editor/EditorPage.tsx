/** Strategy editor (U4b): `/strategi/<p>/<name>/edit` and `/strategi/<p>/<name>/versi`. */
import { NavLink } from "react-router";
import { useOverview } from "../../../api/queries";
import { useCurrentProfile } from "../../../app/profile";
import { u4s } from "../../../i18n/u4strategy";
import { strategyHref } from "../bits";
import { EditTab } from "./EditTab";
import { VersionsTab } from "./VersionsTab";

export interface EditorPageProps {
  profile: string;
  name: string;
  tab: "edit" | "versi";
}

function Tabs({ profile, name }: { profile: string; name: string }) {
  const cls = ({ isActive }: { isActive: boolean }) => `focus-inset px-1 no-underline ${isActive ? "bg-bg-2 text-bright shadow-[inset_0_-2px_0_var(--pri)]" : "text-fg hover:text-bright"}`;
  return (
    <nav aria-label={name} className="flex flex-wrap gap-x-1 border-b border-line">
      <NavLink to={strategyHref(profile, name)} end className={cls}>
        {u4s.backToDetail}
      </NavLink>
      <NavLink to={strategyHref(profile, name, "edit")} className={cls}>
        {u4s.edit}
      </NavLink>
      <NavLink to={strategyHref(profile, name, "versi")} className={cls}>
        {u4s.versions}
      </NavLink>
    </nav>
  );
}

export default function EditorPage({ profile, name, tab }: EditorPageProps) {
  const { pollS } = useCurrentProfile();
  const mode = useOverview(profile, pollS).data?.data.mode ?? null;
  const c = { profile, name, mode };
  return (
    <div className="flex min-w-0 flex-col gap-[0.25lh]">
      <Tabs profile={profile} name={name} />
      {tab === "edit" ? <EditTab c={c} /> : <VersionsTab c={c} />}
    </div>
  );
}
