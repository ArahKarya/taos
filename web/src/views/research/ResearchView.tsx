import { useCurrentProfile } from "../../app/profile";
import { s } from "../../i18n";
import { u2 } from "../../i18n/u2";
import { Empty } from "../../ui/States";
import { ViewTitle } from "../../ui/ViewTitle";
import { LlmPane } from "../system/LlmPane";
import { ChannelsPane } from "./ChannelsPane";
import { EventsPane } from "./EventsPane";
import { PipelinePane } from "./PipelinePane";

export default function ResearchView() {
  const { current } = useCurrentProfile();
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <ViewTitle title={u2.research.title} crumbs={current ? [current] : []} />
      {current ? (
        <>
          <PipelinePane profile={current} />
          <div className="grid gap-x-2 gap-y-[0.25lh] lg:grid-cols-2">
            <EventsPane profile={current} />
            <ChannelsPane profile={current} />
          </div>
          <LlmPane profile={current} />
        </>
      ) : (
        <Empty>{s.overview.noProfiles}</Empty>
      )}
    </div>
  );
}
