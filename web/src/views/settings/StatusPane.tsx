import type { Settings } from "../../api/typesU4";
import { fmt } from "../../i18n";
import { u4 } from "../../i18n/u4settings";
import { fmtDateTime } from "../../lib/time";
import { ModeBadge } from "../../ui/ModeBadge";
import { Pane } from "../../ui/Pane";
import { Tag } from "../../ui/Tag";
import { asMode, short } from "./common";

const t = u4.status;

/** The last automatic rollback, as loud as a kill banner: a web change failed to start. */
export function RecoveryBanner({ settings }: { settings: Settings }) {
  const r = settings.recovery;
  if (!r) return null;
  return (
    <div role="alert" className="recovery-banner" data-testid="recovery">
      <p className="m-0 font-bold">
        <span className="tag tag-danger">[{u4.recovery.title}]</span> {fmt(u4.recovery.body, { at: fmtDateTime(r.at) })}
      </p>
      <dl className="kv m-0 [&_dd]:text-left">
        <dt>{u4.recovery.reason}</dt>
        <dd className="[overflow-wrap:anywhere]">{r.reason}</dd>
        <dt>{u4.recovery.backup}</dt>
        <dd className="[overflow-wrap:anywhere]">{r.restored_backup}</dd>
        <dt>{u4.recovery.failed}</dt>
        <dd>{short(r.failed_hash)}</dd>
      </dl>
      <p className="m-0">{u4.recovery.note}</p>
    </div>
  );
}

function RunningLine({ settings }: { settings: Settings }) {
  const run = settings.running;
  if (run.restart_required === null) return <span className="text-muted">{t.unknownRunning}</span>;
  if (!run.restart_required) {
    return (
      <span>
        <Tag kind="ok" /> <span className="text-muted">{t.inSync}</span>
      </span>
    );
  }
  return (
    <span>
      <Tag kind="warn" /> <span className="text-warn">{t.restartRequired}</span>{" "}
      <a href="#restart" className="text-pri">
        {t.restartLink} →
      </a>
    </span>
  );
}

export function StatusPane({ settings }: { settings: Settings }) {
  const f = settings.file;
  const run = settings.running;
  return (
    <Pane title={t.pane} id="config-status">
      <dl className="kv m-0 [&_dd]:text-left">
        <dt>{t.mode}</dt>
        <dd>
          <ModeBadge mode={asMode(settings.mode)} />
        </dd>
        <dt>{t.file}</dt>
        <dd>
          {f.valid ? <Tag kind="ok" /> : <Tag kind="fail" />} <span className="text-muted">{t.modified} {fmtDateTime(f.modified_at)}</span>
        </dd>
        <dt>{t.fileHash}</dt>
        <dd className="text-bright" title={f.file_hash}>
          {short(f.file_hash)}
        </dd>
        <dt>{t.configHash}</dt>
        <dd title={f.config_hash}>{short(f.config_hash)}</dd>
        <dt>{t.daemon}</dt>
        <dd>
          <Tag kind={run.daemon === "up" ? "ok" : "fail"} label={run.daemon === "up" ? undefined : "DOWN"} /> <span className="text-muted">{t.daemonState[run.daemon] ?? run.daemon}</span>
          {run.started_at ? <span className="text-muted"> · {t.started} {fmtDateTime(run.started_at)}</span> : null}
        </dd>
        <dt>{t.runningHash}</dt>
        <dd title={run.config_hash ?? undefined}>{short(run.config_hash)}</dd>
      </dl>
      <p className="m-0 mt-[0.25lh]">
        <RunningLine settings={settings} />
      </p>
      {!f.valid ? (
        <div className="mt-[0.25lh]" role="alert">
          <p className="m-0 text-loss">
            <Tag kind="fail" /> {t.invalid}
          </p>
          <ul className="m-0 list-none p-0">
            {f.issues.map((i) => (
              <li key={`${i.field}:${i.message}`} className="[overflow-wrap:anywhere]">
                <span className="text-bright">{i.field}</span> <span className="text-muted">{i.message}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </Pane>
  );
}
