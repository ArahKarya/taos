import { useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";
import { useLocation } from "react-router";
import { api } from "../api/endpoints";
import { qk } from "../api/keys";
import type { KillEvent, Overview } from "../api/types";
import { ActionDialog } from "./ActionDialog";
import { activeTrigger, killSpec, panicSpec, resumeSpec, type Venue } from "./killSpecs";
import type { ActionSpec, Outcome } from "./spec";

interface ActionsCtx {
  open: (spec: ActionSpec) => void;
  outcome: Outcome | null;
  dismiss: () => void;
  /** Kill family, built from the cached overview of `profile` (no-op until it is loaded). */
  kill: (profile: string, venue?: Venue) => void;
  panic: (profile: string, venue?: Venue) => void;
  resume: (profile: string, venue?: Venue) => Promise<void>;
}

const Ctx = createContext<ActionsCtx | null>(null);

export const killLatestKey = (p: string) => ["u3", "kill-latest", p] as const;

export function ActionsProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  // A counter in the key remounts the dialog per opening: a fresh idempotency key per intent.
  const [current, setCurrent] = useState<{ spec: ActionSpec; n: number } | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);

  const open = useCallback((spec: ActionSpec) => setCurrent((c) => ({ spec, n: (c?.n ?? 0) + 1 })), []);
  // A confirmation belongs to the screen it was opened on: any navigation closes it (the outcome
  // line under the status bar keeps a settled result).
  // Exception: the action's own follow-up navigation (`spec.onDone`, e.g. to the new strategy)
  // keeps the dialog so its outcome stays readable.
  const { key: locationKey } = useLocation();
  const [openedAt, setOpenedAt] = useState(locationKey);
  const [ownNav, setOwnNav] = useState(false);
  if (openedAt !== locationKey) {
    setOpenedAt(locationKey);
    if (ownNav) setOwnNav(false);
    else if (current) setCurrent(null);
  }
  const allowOwnNav = useCallback(() => setOwnNav(true), []);
  const overviewOf = useCallback((p: string) => queryClient.getQueryData<{ data: Overview }>(qk.overview(p))?.data ?? null, [queryClient]);

  const kill = useCallback(
    (p: string, venue: Venue = null) => {
      const ov = overviewOf(p);
      if (ov) open(killSpec(ov, venue));
    },
    [open, overviewOf],
  );
  const panic = useCallback(
    (p: string, venue: Venue = null) => {
      const ov = overviewOf(p);
      if (ov) open(panicSpec(ov, venue));
    },
    [open, overviewOf],
  );
  const resume = useCallback(
    async (p: string, venue: Venue = null) => {
      const ov = overviewOf(p);
      if (!ov) return;
      let trigger: KillEvent | null;
      try {
        const page = await queryClient.fetchQuery({ queryKey: killLatestKey(p), queryFn: () => api.killSwitch(p, { limit: 50 }), staleTime: 0 });
        trigger = activeTrigger(page.items, venue);
      } catch {
        trigger = null; // The dialog then states only the general CLI rule.
      }
      open(resumeSpec(ov, venue, trigger));
    },
    [open, overviewOf, queryClient],
  );

  const value = useMemo<ActionsCtx>(() => ({ open, outcome, dismiss: () => setOutcome(null), kill, panic, resume }), [open, outcome, kill, panic, resume]);

  return (
    <Ctx.Provider value={value}>
      {children}
      {current ? <ActionDialog key={current.n} spec={current.spec} onClose={() => setCurrent(null)} onOutcome={setOutcome} onOwnNavigation={allowOwnNav} /> : null}
    </Ctx.Provider>
  );
}

export function useActions(): ActionsCtx {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useActions outside ActionsProvider");
  return ctx;
}
