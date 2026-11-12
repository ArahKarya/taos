import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useActions } from "../../../actions/ActionsProvider";
import type { Actor } from "../../../actions/actor";
import { apiU4 } from "../../../api/endpointsU4";
import { qkU4s, strategyInvalidate } from "../../../api/queriesU4strategy";
import type { StrategySource, Validation } from "../../../api/typesU4";
import { fmt } from "../../../i18n";
import { cannotActText } from "../../../i18n/u3";
import { u4s } from "../../../i18n/u4strategy";
import { activationBinding, type Binding } from "../../../lib/editor";
import { activateSpec, archiveSpec, restoreSpec, type Ctx } from "./specs";

/** Activation target: the live file, or a stored version (exact content fetched by id). */
export interface ActivateTarget {
  versionId: number | null;
  sha: string;
}

const BIND_TEXT: Record<Exclude<Binding, "ok">, string> = { stale: u4s.actions.bindStale, no_dry_run: u4s.actions.bindNoDryRun, empty: u4s.actions.bindEmpty };

/**
 * Fetches the exact text FRESH (never a cached copy), validates THAT text (dry-run) and opens
 * the activation dialog only when the text's own sha256 and the dry-run's sha256 both equal the
 * sha256 that will be sent (review M1). Otherwise: a "stale, reloaded" line and a refetch.
 */
export function useActivate(c: Ctx) {
  const actions = useActions();
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const fresh = async (t: ActivateTarget): Promise<{ text: string | null; sha: string }> => {
    if (t.versionId === null) {
      const s = (await queryClient.fetchQuery({ queryKey: qkU4s.source(c.profile, c.name), queryFn: () => apiU4.source(c.profile, c.name), staleTime: 0 })).data;
      return { text: s.content, sha: s.sha256 };
    }
    const v = (await queryClient.fetchQuery({ queryKey: qkU4s.version(c.profile, c.name, t.versionId), queryFn: () => apiU4.version(c.profile, c.name, t.versionId as number), staleTime: 0 })).data;
    return { text: v.content, sha: v.sha256 };
  };
  const refuse = (b: Exclude<Binding, "ok">) => {
    setProblem(BIND_TEXT[b]);
    for (const key of strategyInvalidate(c.profile, c.name)) void queryClient.invalidateQueries({ queryKey: key });
  };
  const open = async (t: ActivateTarget) => {
    setProblem(null);
    if (!t.sha) return refuse("empty");
    setBusy(true);
    try {
      const shown = await fresh(t);
      if (shown.text === null) return refuse("stale");
      let validation: Validation | null = null;
      try {
        validation = (await apiU4.validate(c.profile, shown.text, c.name)).data;
      } catch {
        validation = null;
      }
      const b = activationBinding({ sendSha: t.sha, textSha: shown.sha, validationSha: validation?.sha256 ?? null });
      if (b !== "ok") return refuse(b);
      actions.open(activateSpec(c, { text: shown.text, sha: t.sha, versionId: t.versionId, validation }));
    } catch {
      refuse("stale");
    } finally {
      setBusy(false);
    }
  };
  return { open, busy, problem };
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
  const why = off ? cannotActText(actor.reasonCode) : dirty ? u4s.actions.saveFirst : activate.problem;
  const stagedSha = source.staged?.sha256 ?? "";
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-[0.25lh]">
        {source.staged ? (
          <button type="button" className="btn btn-warn" disabled={off || dirty || activate.busy || !stagedSha} onClick={() => void activate.open({ versionId: source.staged?.version_id ?? null, sha: stagedSha })}>
            {fmt(u4s.actions.activateStaged, { id: source.staged.version_id })}…
          </button>
        ) : null}
        {!archived && status !== "active" && source.content !== null ? (
          <button type="button" className="btn btn-warn" disabled={off || dirty || activate.busy || !source.sha256} onClick={() => void activate.open({ versionId: null, sha: source.sha256 })}>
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
      {why ? (
        <p className={`m-0 ${activate.problem && why === activate.problem ? "text-warn" : "text-muted"}`} role={activate.problem && why === activate.problem ? "alert" : undefined} data-testid="activate-why">
          {why}
        </p>
      ) : null}
    </div>
  );
}
