/**
 * Pengaturan (U4a): the curated config model with a review step, staged loosening, API keys
 * (write-only), and the daemon restart with its brick guard. Edits live only in this view's
 * memory; a `stale_base` refusal keeps them and asks for a reload before the next review.
 */
import { useCallback, useMemo, useState } from "react";
import { useActor } from "../../actions/actor";
import { Identity } from "../../actions/Identity";
import type { ApiError } from "../../api/client";
import { useSettings } from "../../api/queriesU4settings";
import type { Settings } from "../../api/typesU4";
import { useCurrentProfile } from "../../app/profile";
import { useOverview } from "../../api/queries";
import { s } from "../../i18n";
import { a1 } from "../../i18n/a1";
import { u4 } from "../../i18n/u4settings";
import { AUTOPILOT_SECTION } from "../../lib/autopilot";
import { buildPatch, pruneDraft, type Draft, type DraftValue } from "../../lib/settings";
import type { RestartWatch } from "../../lib/restart";
import { isBack } from "../../lib/restart";
import { Empty, ErrorState, Skeleton } from "../../ui/States";
import { ViewTitle } from "../../ui/ViewTitle";
import { asMode } from "./common";
import { CliPane, ReviewBar, Sections, StaleBanner } from "./EditorPanes";
import { RestartPane } from "./RestartPane";
import { SecretsPane } from "./SecretsPane";
import { StagedPane } from "./StagedPane";
import { RecoveryBanner, StatusPane } from "./StatusPane";

function Jump({ autopilot }: { autopilot: boolean }) {
  const items: [string, string][] = [
    ["#config-status", u4.nav.config],
    ...(autopilot ? ([["#section-autopilot", a1.settings.section]] as [string, string][]) : []),
    ["#kunci", u4.nav.keys],
    ["#restart", u4.nav.restart],
    ["#cli-only", u4.nav.cli],
  ];
  return (
    <nav aria-label={u4.title} className="flex flex-wrap gap-x-2 text-muted">
      {items.map(([href, label]) => (
        <a key={href} href={href} className="text-pri">
          {label}
        </a>
      ))}
    </nav>
  );
}

function Body({ profile }: { profile: string }) {
  const [watch, setWatch] = useState<RestartWatch | null>(null);
  const [draft, setDraft] = useState<Draft>({});
  const [stale, setStale] = useState(false);
  const [following, setFollowing] = useState(false);
  const q = useSettings(profile, following);
  const actor = useActor(profile);
  const { pollS } = useCurrentProfile();
  // The overview's mode is the running daemon's view; either live mode makes venue keys CLI-only.
  const overviewMode = useOverview(profile, pollS).data?.data.mode ?? null;
  const settings: Settings | undefined = q.data?.data;
  // The fast poll stops once the daemon is back; the result stays on screen until the next restart.
  if (following && watch && isBack(watch, settings, q.isError)) setFollowing(false);
  const patch = useMemo(() => (settings ? buildPatch(settings, draft) : null), [settings, draft]);

  const onChange = useCallback((path: string, value: DraftValue) => setDraft((d) => ({ ...d, [path]: value })), []);
  const onReset = useCallback((path: string) => setDraft((d) => Object.fromEntries(Object.entries(d).filter(([k]) => k !== path))), []);
  const onFail = useCallback((e: ApiError) => {
    if (e.details?.result_code === "stale_base") setStale(true);
  }, []);
  const reload = async () => {
    const r = await q.refetch();
    if (r.data) setDraft((d) => pruneDraft(r.data.data, d));
    setStale(false);
  };

  if (q.isPending) return <Skeleton lines={10} width={70} />;
  if (!settings || !patch) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />;
  return (
    <>
      <RecoveryBanner settings={settings} />
      {stale ? <StaleBanner onReload={() => void reload()} reloading={q.isFetching} /> : null}
      <Jump autopilot={settings.sections.some((x) => x.key === AUTOPILOT_SECTION)} />
      <div className="grid gap-x-2 gap-y-[0.25lh] lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        <StatusPane settings={settings} />
        <StagedPane profile={profile} settings={settings} receivedAt={q.dataUpdatedAt} />
      </div>
      <Identity actor={actor} />
      <Sections settings={settings} draft={draft} disabled={stale} onChange={onChange} onReset={onReset} />
      <ReviewBar profile={profile} settings={settings} patch={patch} onDiscard={() => setDraft({})} onApplied={() => setDraft({})} onFail={onFail} />
      <SecretsPane profile={profile} mode={asMode(settings.mode)} runningMode={overviewMode} />
      <RestartPane
        profile={profile}
        settings={settings}
        watch={watch}
        pollFailed={q.isError}
        onStarted={(w) => {
          setWatch(w);
          setFollowing(true);
        }}
      />
      <CliPane profile={profile} settings={settings} />
    </>
  );
}

export default function SettingsView() {
  const { current } = useCurrentProfile();
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <ViewTitle title={u4.title} crumbs={current ? [current] : []} />
      {!current ? <Empty>{s.overview.noProfiles}</Empty> : <Body key={current} profile={current} />}
    </div>
  );
}
