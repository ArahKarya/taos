import { useActions } from "../../actions/ActionsProvider";
import { Identity } from "../../actions/Identity";
import { useActor } from "../../actions/actor";
import { apiU3 } from "../../api/endpointsU3";
import { qk } from "../../api/keys";
import { qkU3, useFeesToWaive } from "../../api/queriesU3";
import type { Mode } from "../../api/types";
import type { FeeToWaive } from "../../api/typesU3";
import { fmt } from "../../i18n";
import { u3 } from "../../i18n/u3";
import { fmtNum } from "../../lib/decimal";
import { fmtDateTime } from "../../lib/time";
import { Pane } from "../../ui/Pane";
import { Empty, QueryView } from "../../ui/States";

const t = u3.fees;

/** Failed-transaction fees that still count against the daily loss limit, with "waive" (reason required). */
export function FeesPane({ profile, mode }: { profile: string; mode: Mode | null }) {
  const q = useFeesToWaive(profile);
  const actions = useActions();
  const actor = useActor();
  const waive = (f: FeeToWaive) =>
    actions.open({
      kind: "fee_waive",
      profile,
      mode,
      title: fmt(t.title, { id: f.tx_id }),
      effect: fmt(t.effect, { fee: fmtNum(f.fee), asset: f.fee_asset, id: f.tx_id }),
      facts: [
        { label: u3.dialog.profile, value: profile },
        { label: u3.dialog.venue, value: f.venue },
        { label: "tx", value: f.tx_id },
        { label: "fee", value: `${fmtNum(f.fee)} ${f.fee_asset}` },
      ],
      confirmLabel: t.waive,
      run: (a) => apiU3.feeWaive(profile, f.tx_id, a),
      invalidate: [qkU3.fees(profile), qk.risk(profile), qk.overview(profile), ["u2", "audit", profile]],
    });
  return (
    <Pane title={t.pane} id="fees" aside={q.data ? <span>{q.data.data.length}</span> : null}>
      <QueryView query={q} lines={2}>
        {({ data }) =>
          data.length === 0 ? (
            <Empty>{t.empty}</Empty>
          ) : (
            <ul className="m-0 list-none p-0">
              {data.map((f) => (
                <li key={f.tx_id} className="flex flex-wrap items-center gap-x-1 border-b border-dashed border-line py-[0.25lh] last:border-b-0">
                  <span className="text-muted">{fmtDateTime(f.failed_at)}</span>
                  <span className="text-bright">{f.venue}</span>
                  <span>tx {f.tx_id}</span>
                  <span className="text-loss">
                    {fmtNum(f.fee)} {f.fee_asset}
                  </span>
                  {f.error ? <span className="min-w-0 text-muted">· {f.error}</span> : null}
                  <button type="button" className="btn btn-sm ml-auto" disabled={!actor.canAct} onClick={() => waive(f)}>
                    {t.waive}…
                  </button>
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
