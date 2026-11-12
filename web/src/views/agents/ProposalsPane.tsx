import { useActions } from "../../actions/ActionsProvider";
import { Identity } from "../../actions/Identity";
import { useActor } from "../../actions/actor";
import { apiU3 } from "../../api/endpointsU3";
import { qkU2 } from "../../api/queriesU2";
import { qkU3, useMemoryProposals } from "../../api/queriesU3";
import type { Mode } from "../../api/types";
import type { MemoryProposal } from "../../api/typesU3";
import { fmt } from "../../i18n";
import { u3 } from "../../i18n/u3";
import { fmtDateTime } from "../../lib/time";
import { Pane } from "../../ui/Pane";
import { Empty, QueryView } from "../../ui/States";

const t = u3.memory;

/** Pending memory proposals with accept / reject (one confirm each; reject takes an optional reason). */
export function ProposalsPane({ profile, mode }: { profile: string; mode: Mode | null }) {
  const q = useMemoryProposals(profile);
  const actions = useActions();
  const actor = useActor();
  const decide = (p: MemoryProposal, decision: "accept" | "reject") => {
    const target = t.targets[p.target] ?? p.target;
    actions.open({
      kind: decision === "accept" ? "memory_accept" : "memory_reject",
      profile,
      mode,
      title: decision === "accept" ? t.titleAccept : t.titleReject,
      effect: decision === "accept" ? fmt(t.effectAccept, { target }) : t.effectReject,
      facts: [
        { label: u3.dialog.profile, value: profile },
        { label: "target", value: target },
        { label: "entri", value: p.entry },
      ],
      confirmLabel: decision === "accept" ? t.accept : t.reject,
      run: (a) => apiU3.memoryDecide(profile, p.id, decision, a),
      invalidate: [qkU3.proposals(profile), qkU2.memory(profile), ["u2", "audit", profile]],
    });
  };
  return (
    <Pane title={t.pane} id="proposals" aside={q.data ? <span>{q.data.data.length}</span> : null}>
      <QueryView query={q} lines={2}>
        {({ data }) =>
          data.length === 0 ? (
            <Empty>{t.empty}</Empty>
          ) : (
            <ul className="m-0 list-none p-0">
              {data.map((p) => (
                <li key={p.id} className="border-b border-dashed border-line py-[0.25lh] last:border-b-0" data-testid="proposal">
                  <div className="text-muted">
                    {fmtDateTime(p.created_at)} · {t.targets[p.target] ?? p.target}
                  </div>
                  <p className="m-0 text-bright [overflow-wrap:anywhere]">{p.entry}</p>
                  <div className="mt-[0.25lh] flex gap-1">
                    <button type="button" className="btn btn-sm" disabled={!actor.canAct} onClick={() => decide(p, "accept")}>
                      {t.accept}…
                    </button>
                    <button type="button" className="btn btn-sm" disabled={!actor.canAct} onClick={() => decide(p, "reject")}>
                      {t.reject}…
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )
        }
      </QueryView>
      <Identity actor={actor} className="mt-[0.25lh]" />
    </Pane>
  );
}
