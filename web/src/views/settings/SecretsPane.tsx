import { useActions } from "../../actions/ActionsProvider";
import { Identity } from "../../actions/Identity";
import { useActor } from "../../actions/actor";
import { apiU4 } from "../../api/endpointsU4";
import { useSecrets } from "../../api/queriesU4settings";
import type { SecretItem } from "../../api/typesU4";
import type { Mode } from "../../api/types";
import { fmt } from "../../i18n";
import { featureText, formatText, u4 } from "../../i18n/u4settings";
import { fmtDateTime } from "../../lib/time";
import { Pane } from "../../ui/Pane";
import { QueryView } from "../../ui/States";
import { Tag } from "../../ui/Tag";
import { baseFacts, settingsInvalidate } from "./common";

const k = u4.keys;

function RestartHint() {
  return (
    <p className="m-0 text-warn">
      {k.restartAfter}{" "}
      <a href="#restart" className="text-pri">
        {u4.restart.pane} →
      </a>
    </p>
  );
}

function SetTag({ item }: { item: SecretItem }) {
  if (item.set === null) return <Tag kind="skip" label={k.unknown} />;
  return item.set ? <Tag kind="ok" label={k.set} /> : <Tag kind={item.required ? "fail" : "off"} label={k.unset} />;
}

/** Venue credentials (U4a review L3): `secret-set` is refused in live modes. */
export const isVenueKey = (item: SecretItem): boolean => item.features.some((f) => f.startsWith("venue_") || f === "solana_rpc");

function KeyRow({ profile, mode, item, canAct, liveAny }: { profile: string; mode: Mode | null; item: SecretItem; canAct: boolean; liveAny: boolean }) {
  const cliOnly = liveAny && isVenueKey(item);
  const actions = useActions();
  const facts = [...baseFacts(profile, mode), { label: k.name, value: item.name }, { label: k.format, value: formatText(item.format) }];
  const warnRequired = item.required ? <p className="m-0 text-warn">{k.requiredWarn}</p> : null;
  const set = () =>
    actions.open({
      kind: "secret-set",
      profile,
      mode,
      title: fmt(k.titleSet, { name: item.name }),
      effect: k.effectSet,
      facts,
      secret: { name: item.name, hint: formatText(item.format) },
      confirmLabel: k.setBtn.replace("…", ""),
      run: (a) => apiU4.secretSet(profile, item.name, a),
      invalidate: settingsInvalidate(profile),
      describe: () => <RestartHint />,
    });
  const unset = () =>
    actions.open({
      kind: "secret-unset",
      profile,
      mode,
      title: fmt(k.titleUnset, { name: item.name }),
      effect: fmt(k.effectUnset, { name: item.name }),
      facts,
      detail: warnRequired,
      confirmLabel: k.unsetBtn.replace("…", ""),
      run: (a) => apiU4.secretUnset(profile, item.name, a),
      invalidate: settingsInvalidate(profile),
      describe: () => <RestartHint />,
    });
  return (
    <li className="secret-row" data-testid={`secret-${item.name}`}>
      <span className="secret-name font-bold text-bright [overflow-wrap:anywhere]">{item.name}</span>
      <span className="secret-state">
        <SetTag item={item} />
        {item.required ? <span className="text-warn"> {k.required}</span> : item.required === false ? <span className="text-muted"> {k.no} {k.required}</span> : null}
      </span>
      <span className="secret-meta text-muted">
        {k.features}: <span className="text-fg">{item.features.map(featureText).join(", ") || "-"}</span> · {k.format}: {formatText(item.format)}
        {item.changed_at ? ` · ${k.changed} ${fmtDateTime(item.changed_at)}` : ""}
      </span>
      <span className="secret-actions flex flex-wrap gap-x-1">
        {cliOnly ? null : (
          <button type="button" className="btn btn-sm" disabled={!canAct} onClick={set}>
            {item.set ? k.replaceBtn : k.setBtn}
          </button>
        )}
        {item.set !== false ? (
          <button type="button" className="btn btn-sm btn-outline-danger" disabled={!canAct} onClick={unset}>
            {k.unsetBtn}
          </button>
        ) : null}
      </span>
      {cliOnly ? <span className="secret-meta text-warn">{k.venueCliOnly}</span> : null}
    </li>
  );
}

/** Names, set/unset, required-by, format: never a value, a length or a prefix. */
export function SecretsPane({ profile, mode, runningMode }: { profile: string; mode: Mode | null; runningMode?: string | null }) {
  // File mode OR running mode live (unknown file mode counts as live, like the server).
  const liveAny = mode === null || mode === "live" || mode === "live_micro" || runningMode === "live" || runningMode === "live_micro";
  const q = useSecrets(profile);
  const actor = useActor(profile);
  return (
    <Pane title={k.pane} id="kunci">
      <p className="m-0 mb-[0.25lh] text-muted">{k.note}</p>
      <QueryView query={q} lines={4}>
        {({ data }) => (
          <>
            {data.daemon !== "up" ? <p className="m-0 text-warn">{k.daemonDown}</p> : null}
            {data.restart_required ? (
              <p className="m-0 text-warn">
                <Tag kind="warn" /> {k.restartRequired}{" "}
                <a href="#restart" className="text-pri">
                  {u4.restart.pane} →
                </a>
              </p>
            ) : null}
            <ul className="records m-0 list-none p-0">
              {data.items.map((item) => (
                <KeyRow key={item.name} profile={profile} mode={mode} item={item} canAct={actor.canAct} liveAny={liveAny} />
              ))}
            </ul>
          </>
        )}
      </QueryView>
      <Identity actor={actor} className="mt-[0.25lh]" />
    </Pane>
  );
}
