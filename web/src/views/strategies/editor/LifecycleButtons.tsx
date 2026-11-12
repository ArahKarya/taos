import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useActions } from "../../../actions/ActionsProvider";
import type { Actor } from "../../../actions/actor";
import { apiU4 } from "../../../api/endpointsU4";
import { qkU4s } from "../../../api/queriesU4strategy";
import type { StrategySource, Validation } from "../../../api/typesU4";
import { fmt } from "../../../i18n";
import { cannotActText } from "../../../i18n/u3";
import { u4s } from "../../../i18n/u4strategy";
import { activateSpec, archiveSpec, restoreSpec, type Ctx } from "./specs";

/** Activation target: the live file, or a stored version (exact content fetched by id). */
export interface ActivateTarget {
  versionId: number | null;
  sha: string;
}

/**
 * Fetches the exact text, validates THAT text (dry-run) and opens the activation dialog with
 * both. A failed validation holds the confirm button; the daemon repeats every check anyway.
 */
export function useActivate(c: Ctx) {
  const actions = useActions();
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState(false);
  const open = async (t: ActivateTarget, liveText: string | null) => {
    setBusy(true);
    try {
      const text =
        t.versionId === null
          ? liveText
          : ((await queryClient.fetchQuery({ queryKey: qkU4s.version(c.profile, c.name, t.versionId), queryFn: () => apiU4.version(c.profile, c.name, t.versionId as number), staleTime: Infinity })).data.content ?? null);
      if (text === null) return;
      let validation: Validation | null = null;
      try {
        validation = (await apiU4.validate(c.profile, text, c.name)).data;
      } catch {
        validation = null;
      }
      actions.open(activateSpec(c, { text, sha: t.sha, versionId: t.versionId, validation }));
    } finally {
      setBusy(false);
    }
  };
  return { open, busy };
}

interface Props {
  c: Ctx;
  source: StrategySource;
  actor: Actor;
  /** Unsaved edits: activation uses stored text only. */
  dirty: boolean;
}

/** Activate (live file or staged version), archive, restore — each opens its own confirmation. */
export function LifecycleButtons({ c, source, actor, dirty }: Props) {
  const actions = useActions();
  const activate = useActivate(c);
  const status = source.status;
  const archived = status === "archived";
  const off = !actor.canAct;
  const why = off ? cannotActText(actor.reasonCode) : dirty ? u4s.actions.saveFirst : null;
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-[0.25lh]">
        {source.staged ? (
          <button type="button" className="btn btn-warn" disabled={off || dirty || activate.busy} onClick={() => void activate.open({ versionId: source.staged?.version_id ?? null, sha: source.staged?.sha256 ?? "" }, null)}>
            {fmt(u4s.actions.activateStaged, { id: source.staged.version_id })}…
          </button>
        ) : null}
        {!archived && status !== "active" && source.content !== null ? (
          <button type="button" className="btn btn-warn" disabled={off || dirty || activate.busy} onClick={() => void activate.open({ versionId: null, sha: source.sha256 }, source.content)}>
            {u4s.actions.activate}…
          </button>
        ) : null}
        {!archived ? (
          <button type="button" className="btn btn-outline-danger" disabled={off} onClick={() => actions.open(archiveSpec(c))}>
            {u4s.actions.archive}…
          </button>
        ) : (
          <>
            <button type="button" className="btn" disabled={off} onClick={() => actions.open(restoreSpec(c, "draft"))}>
              {u4s.actions.restoreDraft}…
            </button>
            <button type="button" className="btn" disabled={off} onClick={() => actions.open(restoreSpec(c, "watch"))}>
              {u4s.actions.restoreWatch}…
            </button>
          </>
        )}
      </div>
      {why ? <p className="m-0 text-muted">{why}</p> : null}
    </div>
  );
}
