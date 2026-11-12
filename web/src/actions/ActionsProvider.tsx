import { useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";
import { apiU3 } from "../api/endpointsU3";
import { qk } from "../api/keys";
import type { Overview } from "../api/types";
import type { ResumeRule } from "../api/typesU3";
import { ActionDialog } from "./ActionDialog";
import { killSpec, panicSpec, resumeSpec, type KillScope } from "./killSpecs";
import type { ActionSpec, Outcome } from "./spec";

interface ActionsCtx {
  open: (spec: ActionSpec) => void;
  outcome: Outcome | null;
  dismiss: () => void;
  /** Kill family, built from the cached overview of `profile` (no-op when it is not loaded). */
  kill: (profile: string, target?: KillScope) => void;
  panic: (profile: string, target?: KillScope) => void;
  resume: (profile: string, target?: KillScope) => Promise<void>;
}

const Ctx = createContext<ActionsCtx | null>(null);

export const actionStateKey = (p: string) => ["u3", "action-state", p] as const;

export function ActionsProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  // A counter in the key remounts the dialog per opening: a fresh idempotency key per intent.
  const [current, setCurrent] = useState<{ spec: ActionSpec; n: number } | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);

  const open = useCallback((spec: ActionSpec) => setCurrent((c) => ({ spec, n: (c?.n ?? 0) + 1 })), []);
  const overviewOf = useCallback((p: string) => queryClient.getQueryData<{ data: Overview }>(qk.overview(p))?.data ?? null, [queryClient]);

  const kill = useCallback(
    (p: string, target: KillScope = { scope: "global" }) => {
      const ov = overviewOf(p);
      if (ov) open(killSpec(ov, target));
    },
    [open, overviewOf],
  );
  const panic = useCallback(
    (p: string, target: KillScope = { scope: "global" }) => {
      const ov = overviewOf(p);
      if (ov) open(panicSpec(ov, target));
    },
    [open, overviewOf],
  );
  const resume = useCallback(
    async (p: string, target: KillScope = { scope: "global" }) => {
      const ov = overviewOf(p);
      if (!ov) return;
      let rule: ResumeRule | null;
      try {
        const st = await queryClient.fetchQuery({ queryKey: actionStateKey(p), queryFn: () => apiU3.actionState(p), staleTime: 0 });
        rule = st.data.resume[target.scope === "global" ? "global" : target.venue] ?? null;
      } catch {
        rule = null; // The dialog says the rule is unknown; the server still checks on send.
      }
      open(resumeSpec(ov, target, rule));
    },
    [open, overviewOf, queryClient],
  );

  const value = useMemo<ActionsCtx>(() => ({ open, outcome, dismiss: () => setOutcome(null), kill, panic, resume }), [open, outcome, kill, panic, resume]);

  return (
    <Ctx.Provider value={value}>
      {children}
      {current ? <ActionDialog key={current.n} spec={current.spec} onClose={() => setCurrent(null)} onOutcome={setOutcome} /> : null}
    </Ctx.Provider>
  );
}

export function useActions(): ActionsCtx {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useActions outside ActionsProvider");
  return ctx;
}
