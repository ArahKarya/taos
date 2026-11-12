import { useActions } from "../../actions/ActionsProvider";
import { Identity } from "../../actions/Identity";
import { useActor } from "../../actions/actor";
import { ApiError } from "../../api/client";
import { apiU3 } from "../../api/endpointsU3";
import { qkU2 } from "../../api/queriesU2";
import { qkU3, useMemoryProposals } from "../../api/queriesU3";
import type { Mode } from "../../api/types";
import type { MemoryProposal } from "../../api/typesU3";
import { fmt } from "../../i18n";
import { u2 } from "../../i18n/u2";
import { u3 } from "../../i18n/u3";
import { fmtDateTime } from "../../lib/time";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, NotAvailable, Skeleton } from "../../ui/States";

const t = u3.memory;

/**
 * Pending operator-profile proposals with accept / reject (one confirm each). Accept sends the
 * content check code from the list, so the daemon only accepts the exact text the operator saw.
 */
export function ProposalsPane({ profile, mode }: { profile: string; mode: Mode | null }) {
  const q = useMemoryProposals(profile);
  const actions = useActions();
  const actor = useActor(profile);
  const decide = (p: MemoryProposal, accept: boolean) =>
    actions.open({
      kind: accept ? "memory-accept" : "memory-reject",
      profile,
      mode,
      title: fmt(accept ? t.titleAccept : t.titleReject, { id: p.id }),
      effect: accept ? fmt(t.effectAccept, { check: p.check }) : t.effectReject,
      facts: [
        { label: u3.dialog.profile, value: profile },
        { label: t.entry, value: p.entry },
        { label: t.check, value: p.check },
      ],
      confirmLabel: accept ? t.accept : t.reject,
      run: (a) => (accept ? apiU3.memoryAccept(profile, p, a) : apiU3.memoryReject(profile, p, a)),
      invalidate: [qkU3.proposals(profile), qkU2.memory(profile), ["u2", "audit", profile]],
    });
  const na = q.error instanceof ApiError && q.error.status === 503;
  const items = q.data?.data ?? [];
  return (
    <Pane title={t.pane} id="proposals" aside={q.data ? <span>{items.length}</span> : null}>
      {q.isPending ? <Skeleton lines={2} width={40} /> : null}
      {na ? <NotAvailable>{u2.agents.sessionsNa}</NotAvailable> : null}
      {q.error && !q.data && !na ? <ErrorState error={q.error} onRetry={() => void q.refetch()} /> : null}
      {q.data && items.length === 0 ? <Empty>{t.empty}</Empty> : null}
      {items.length > 0 ? (
        <ul className="m-0 list-none p-0">
          {items.map((p) => (
            <li key={p.id} className="border-b border-dashed border-line py-[0.25lh] last:border-b-0" data-testid="proposal">
              <div className="text-muted">
                #{p.id} · {fmtDateTime(p.created_at)} · {t.check} {p.check}
              </div>
              <p className="m-0 text-bright [overflow-wrap:anywhere]">{p.entry}</p>
              <div className="mt-[0.25lh] flex gap-1">
                <button type="button" className="btn btn-sm" disabled={!actor.canAct} onClick={() => decide(p, true)}>
                  {t.accept}…
                </button>
                <button type="button" className="btn btn-sm" disabled={!actor.canAct} onClick={() => decide(p, false)}>
                  {t.reject}…
                </button>
              </div>
            </li>
          ))}
        </ul>
      ) : null}
      <Identity actor={actor} className="mt-[0.25lh]" />
    </Pane>
  );
}
