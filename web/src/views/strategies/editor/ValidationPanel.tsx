import type { ValidationState } from "../../../api/queriesU4strategy";
import { lastValidation } from "../../../api/queriesU4strategy";
import type { ValidateError, Validation } from "../../../api/typesU4";
import { fmt } from "../../../i18n";
import { errorText } from "../../../i18n/u3";
import { u4s, validationCodeText } from "../../../i18n/u4strategy";
import { Tag } from "../../../ui/Tag";

function ErrorRow({ e, onJump }: { e: ValidateError; onJump?: (line: number) => void }) {
  return (
    <li className="grid grid-cols-[10ch_minmax(0,1fr)] gap-x-1">
      {e.line !== null && onJump ? (
        <button type="button" className="focus-inset cursor-pointer border-0 bg-transparent p-0 text-left font-[inherit] text-loss underline" onClick={() => onJump(e.line as number)}>
          {fmt(u4s.validation.line, { n: e.line })}
        </button>
      ) : (
        <span className="text-muted">{e.line !== null ? fmt(u4s.validation.line, { n: e.line }) : u4s.validation.general}</span>
      )}
      <span className="[overflow-wrap:anywhere]">
        <span className="font-bold text-bright">{validationCodeText(e.code)}</span>
        {e.path ? <span className="text-muted"> {e.path}</span> : null} <span>{e.message}</span>
      </span>
    </li>
  );
}

/** Errors (with a jump to the line), notes, and what a save would do. Also used in dialogs. */
export function ValidationResult({ v, onJump }: { v: Validation; onJump?: (line: number) => void }) {
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <p className="m-0">
        {v.valid ? <Tag kind="ok" /> : <Tag kind="fail" />} <span className={v.valid ? "text-profit" : "text-loss"}>{v.valid ? u4s.validation.ok : fmt(u4s.validation.errors, { n: v.errors.length })}</span>
        <span className="text-muted"> · sha256 {v.sha256.slice(0, 12)}… · {v.bytes} B</span>
      </p>
      {v.errors.length > 0 ? (
        <ul className="m-0 list-none p-0" data-testid="validation-errors">
          {v.errors.map((e, i) => (
            <ErrorRow key={`${e.code}-${e.line ?? "x"}-${i}`} e={e} onJump={onJump} />
          ))}
        </ul>
      ) : null}
      {v.notes.length > 0 ? (
        <div>
          <span className="text-muted">── {u4s.validation.notes}</span>
          <ul className="m-0 list-none p-0">
            {v.notes.map((n) => (
              <li key={n} className="text-info">
                · {n}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {v.save ? <p className="m-0 text-muted">{fmt(u4s.validation.save, { mode: u4s.validation.saveMode[v.save.mode] ?? v.save.mode })}</p> : null}
    </div>
  );
}

export function ValidationPanel({ state, id, onJump }: { state: ValidationState; id: string; onJump: (line: number) => void }) {
  const v = lastValidation(state);
  return (
    <div id={id} aria-live="polite" className="min-w-0">
      <span className="text-muted">── {u4s.validation.pane}</span>
      {state.s === "checking" ? (
        <span className="text-info">
          {" "}
          {u4s.validation.checking}
          <span className="cursor-block ml-1" aria-hidden="true" />
        </span>
      ) : null}
      {state.s === "error" ? (
        <p className="m-0 text-warn">
          <Tag kind="skip" label=" ?? " />{" "}
          {state.error.code === "token_mode" ? u4s.validation.tokenMode : state.error.status === 0 || state.error.status >= 500 ? fmt(u4s.validation.failed, { msg: errorText(state.error.code) }) : `${u4s.validation.unavailable}: ${errorText(state.error.code)}`}
        </p>
      ) : null}
      {v && state.s !== "error" ? <ValidationResult v={v} onJump={onJump} /> : null}
    </div>
  );
}
