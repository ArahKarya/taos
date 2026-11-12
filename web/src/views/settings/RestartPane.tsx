import { useActions } from "../../actions/ActionsProvider";
import { Identity } from "../../actions/Identity";
import { useActor } from "../../actions/actor";
import { apiU4 } from "../../api/endpointsU4";
import type { Settings } from "../../api/typesU4";
import { fmt } from "../../i18n";
import { u4 } from "../../i18n/u4settings";
import { useNow } from "../../lib/remaining";
import { isBack, restartPhase, type RestartWatch } from "../../lib/restart";
import { Pane } from "../../ui/Pane";
import { Tag } from "../../ui/Tag";
import { asMode, baseFacts, settingsInvalidate, short } from "./common";

const t = u4.restart;

function Progress({ profile, watch, settings, failed }: { profile: string; watch: RestartWatch; settings: Settings | undefined; failed: boolean }) {
  const now = useNow();
  const p = restartPhase(watch, settings, failed, now);
  if (p.s === "back") {
    return (
      <div aria-live="polite" data-testid="restart-progress" data-phase="back">
        <p className="m-0">
          <Tag kind="ok" /> <span className="text-bright">{t.back}</span>
        </p>
        <p className="m-0">
          {t.newHash}: <span className="font-bold text-bright" data-testid="restart-hash">{short(p.runningHash)}</span>
          {watch.expectedHash ? <span className="text-muted"> · {t.expected} {short(watch.expectedHash)}</span> : null}
        </p>
        {p.rolledBack ? (
          <p className="m-0 font-bold text-loss" role="alert">
            <span className="tag tag-danger">[ROLLBACK]</span> {t.rolledBack}
          </p>
        ) : (
          <p className="m-0 text-profit">{t.noRollback}</p>
        )}
      </div>
    );
  }
  return (
    <div aria-live="polite" data-testid="restart-progress" data-phase={p.s}>
      <p className="m-0">
        <span className="tag tag-info">[ .. ]</span> {p.s === "down" ? t.down : t.waiting} <span className="text-muted">· {fmt(t.elapsed, { s: p.elapsedS })}</span>
        <span className="cursor-block ml-1" aria-hidden="true" />
      </p>
      {p.slow ? <p className="m-0 text-warn">{fmt(t.slow, { s: p.elapsedS, profile })}</p> : null}
    </div>
  );
}

interface Props {
  profile: string;
  settings: Settings;
  watch: RestartWatch | null;
  pollFailed: boolean;
  onStarted: (watch: RestartWatch) => void;
}

/** Restart with typed confirmation, then follow the daemon until it is back on the new config. */
export function RestartPane({ profile, settings, watch, pollFailed, onStarted }: Props) {
  const actions = useActions();
  const actor = useActor(profile);
  const mode = asMode(settings.mode);
  const needed = settings.running.restart_required === true;
  const open = () =>
    actions.open({
      kind: "daemon-restart",
      profile,
      mode,
      title: t.title,
      effect: t.effect,
      facts: [...baseFacts(profile, mode), { label: u4.status.fileHash, value: short(settings.file.file_hash) }, { label: u4.status.runningHash, value: short(settings.running.config_hash) }],
      rules: <p className="m-0 text-muted">{t.guard}</p>,
      confirmLabel: t.confirm,
      run: (a) => apiU4.daemonRestart(profile, a),
      invalidate: settingsInvalidate(profile),
      onDone: (r) => {
        const hash = typeof r.result.config_hash === "string" ? r.result.config_hash : null;
        onStarted({ since: Date.now(), prevStarted: settings.running.started_at, expectedHash: hash, prevRecoveryAt: settings.recovery?.at ?? null });
      },
    });
  return (
    <Pane title={t.pane} id="restart" aside={needed ? <span className="tag tag-warn">[RESTART]</span> : null}>
      <p className={`m-0 ${needed ? "text-warn" : "text-muted"}`}>{needed ? t.needed : t.notNeeded}</p>
      <p className="m-0 text-muted">{t.guard}</p>
      <div className="mt-[0.25lh] flex flex-wrap items-center gap-x-2">
        <button type="button" className={`btn ${needed ? "btn-warn" : ""}`} disabled={!actor.canAct || (watch !== null && !isBack(watch, settings, pollFailed))} onClick={open}>
          {t.button}
        </button>
      </div>
      {watch ? (
        <div className="mt-[0.25lh]">
          <Progress profile={profile} watch={watch} settings={settings} failed={pollFailed} />
        </div>
      ) : null}
      <Identity actor={actor} className="mt-[0.25lh]" />
    </Pane>
  );
}
