import { useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router";
import type { ApiError } from "../api/client";
import { fmt } from "../i18n";
import { cannotActText, errorText, outcomeText, u3 } from "../i18n/u3";
import { confirmFields, confirmMatches, modeMatches, policyFor, REASON_MAX, submitBlock } from "../lib/confirm";
import { Identity } from "./Identity";
import { useActor } from "./actor";
import { auditIdOf, type ActionSpec, type Outcome } from "./spec";
import { useActionRunner, type Phase } from "./useActionRunner";

const d = u3.dialog;

export function auditHref(profile: string, auditId: string | null): string {
  return `/audit/${encodeURIComponent(profile)}${auditId ? `?id=${encodeURIComponent(auditId)}` : ""}`;
}

/** Text for a failed send: a daemon refusal is translated by its `result_code`. */
export function failText(error: ApiError): string {
  const rc = typeof error.details?.result_code === "string" ? error.details.result_code : null;
  return errorText(error.code, rc);
}

function LiveBand({ mode }: { mode: ActionSpec["mode"] | undefined }) {
  if (mode !== "live" && mode !== "live_micro") return null;
  return (
    <p className={`m-0 mb-[0.5lh] px-1 font-bold ${mode === "live" ? "tag-danger" : "tag-warn"}`} role="note" data-testid="live-band">
      [{mode.toUpperCase()}] {mode === "live" ? d.liveWarn : d.liveMicroWarn}
    </p>
  );
}

function AuditLink({ profile, actionId }: { profile: string; actionId: unknown }) {
  const id = auditIdOf(actionId);
  if (!id) return null;
  return (
    <p className="m-0 text-muted">
      audit {String(actionId)} ·{" "}
      <Link to={auditHref(profile, id)} className="text-pri">
        {d.audit} →
      </Link>
    </p>
  );
}

function PhaseLine({ phase, spec, onRetry, retryBlock }: { phase: Phase; spec: ActionSpec; onRetry: () => void; retryBlock: string | null }) {
  if (phase.s === "idle") return null;
  if (phase.s === "pending") {
    return (
      <p className="m-0">
        <span className="tag tag-info">[ .. ]</span> {d.pending}
        <span className="cursor-block ml-1" aria-hidden="true" />
      </p>
    );
  }
  if (phase.s === "ok") {
    const r = phase.result;
    return (
      <div>
        <p className="m-0" data-testid="outcome">
          <span className="tag tag-ok">[ OK ]</span> <span className="text-bright">{outcomeText(spec.kind, r.result_code)}</span>
          {r.status === "accepted" ? <span className="text-muted"> · {d.accepted}</span> : null}
        </p>
        {spec.describe?.(r)}
        {r.replayed ? <p className="m-0 text-muted">{d.replayed}</p> : null}
        <AuditLink profile={spec.profile} actionId={r.action_id} />
      </div>
    );
  }
  const retryAfter = phase.error.retryAfterS;
  return (
    <div>
      <p className="m-0" data-testid="outcome">
        <span className="tag tag-fail">[FAIL]</span> <span className="text-bright">{failText(phase.error)}</span>
        {retryAfter ? <span className="text-muted"> · {fmt(d.retryAfter, { s: retryAfter })}</span> : null}
      </p>
      <AuditLink profile={spec.profile} actionId={phase.error.details?.action_id} />
      {phase.unknown ? (
        <>
          <p className="m-0 text-warn">{d.retryNote}</p>
          {/* Never a silent no-op: the resend is disabled with its reason (e.g. the secret must
              be typed again) until it can actually be sent. */}
          <button type="button" className="btn mt-[0.25lh]" onClick={onRetry} disabled={retryBlock !== null} aria-describedby={retryBlock ? "retry-block" : undefined}>
            {d.retry}
          </button>
          {retryBlock ? (
            <p id="retry-block" className="m-0 text-warn">
              {retryBlock}
            </p>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

function outcomeOf(phase: Phase, spec: ActionSpec): Outcome | null {
  if (phase.s === "ok") {
    return { ok: true, profile: spec.profile, title: spec.title, text: outcomeText(spec.kind, phase.result.result_code), auditId: auditIdOf(phase.result.action_id), at: Date.now() };
  }
  if (phase.s === "fail") {
    return { ok: false, profile: spec.profile, title: spec.title, text: failText(phase.error), auditId: auditIdOf(phase.error.details?.action_id), at: Date.now() };
  }
  return null;
}

interface Props {
  spec: ActionSpec;
  onClose: () => void;
  onOutcome: (o: Outcome) => void;
  /** Called right before `spec.onDone`, which may navigate: that navigation keeps the dialog. */
  onOwnNavigation?: () => void;
}

/**
 * Terminal-style confirmation. A modal <dialog> (focus trap, Esc = cancel) that states profile,
 * mode, scope and what will happen; asks for the profile name and/or a reason where the policy
 * (local + server declaration) says so; sends once per opening (useActionRunner); shows the
 * outcome in place and reports it to the outcome line under the status bar.
 */
export function ActionDialog({ spec, onClose, onOutcome, onOwnNavigation }: Props) {
  const ref = useRef<HTMLDialogElement>(null);
  const closeBtn = useRef<HTMLButtonElement>(null);
  const actor = useActor(spec.profile);
  const policy = policyFor(spec.kind, actor.meta, spec.risk);
  const [typed, setTyped] = useState("");
  const [typedMode, setTypedMode] = useState("");
  const [reason, setReason] = useState("");
  // Write-only secret: component state of this one dialog, cleared as soon as it is sent; the
  // dialog unmounts on close, so nothing of it outlives the dialog.
  const [secret, setSecret] = useState("");
  const runner = useActionRunner(spec.run, spec.invalidate);
  const ids = { title: useId(), typed: useId(), mode: useId(), secret: useId(), reason: useId(), block: useId() };

  useEffect(() => {
    const dialog = ref.current;
    if (dialog && !dialog.open) dialog.showModal();
    dialog?.querySelector<HTMLElement>("[data-autofocus]")?.focus();
  }, []);

  const phase = runner.phase;
  useEffect(() => {
    const o = outcomeOf(phase, spec);
    if (o) onOutcome(o);
    if (phase.s === "ok") {
      if (spec.onDone) onOwnNavigation?.();
      spec.onDone?.(phase.result);
      closeBtn.current?.focus();
    }
    if (phase.s === "fail") spec.onFail?.(phase.error);
    // Report each settled phase once; spec/onOutcome identity changes must not re-report.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [phase]);

  const block = submitBlock({
    policy,
    profile: spec.profile,
    typed,
    reason,
    pending: phase.s === "pending",
    canAct: actor.canAct,
    done: phase.s === "ok",
    mode: spec.confirmMode,
    typedMode,
    secret,
    held: spec.held ?? null,
  });
  const send = () => {
    if (block) return;
    const value = policy.secret ? secret : undefined;
    setSecret("");
    void runner.send({ ...confirmFields(policy, spec.profile, reason, spec.confirmMode), ...(value !== undefined ? { secretValue: value } : {}) });
  };
  const btnClass = policy.risk === "reduce" ? "btn-danger" : policy.risk === "increase" ? "btn-warn" : "btn-pri";
  const blockText = block === "cannot_act" ? cannotActText(actor.reasonCode) : block === "held" ? (spec.held ?? "") : block ? (d.block[block] ?? "") : "";
  const typedOk = confirmMatches(typed, spec.profile);
  const modeOk = modeMatches(typedMode, spec.confirmMode ?? "");
  const done = phase.s === "ok";

  return (
    <dialog
      ref={ref}
      className="tui-dialog action-dialog"
      data-risk={policy.risk}
      data-kind={spec.kind}
      aria-labelledby={ids.title}
      onClose={onClose}
      onCancel={(e) => {
        // Esc always cancels, even while pending: the request is not aborted and its outcome
        // still reaches the outcome line under the status bar.
        e.preventDefault();
        onClose();
      }}
    >
      <form
        className="pane m-0 border-0"
        onSubmit={(e) => {
          e.preventDefault();
          send();
        }}
      >
        <div className="pane-title">
          <h2 id={ids.title} className="title-text m-0 text-[1em]">
            {d.title} · {spec.title}
          </h2>
          <button type="button" className="title-aside focus-inset cursor-pointer border-0 bg-transparent font-[inherit] hover:text-bright" onClick={onClose} aria-label={d.escLabel}>
            <span className="max-md:hidden">{d.esc} </span>[×]
          </button>
        </div>
        <LiveBand mode={spec.bandMode ?? spec.mode} />
        <dl className="kv m-0 mb-[0.5lh] [&_dd]:text-left">
          {spec.facts.map((f) => (
            <div key={f.label} className="contents">
              <dt>{f.label}</dt>
              <dd className={f.tone === "danger" ? "font-bold text-loss" : f.tone === "warn" ? "text-warn" : "text-bright"}>{f.value}</dd>
            </div>
          ))}
        </dl>
        <h3 className="m-0 text-[1em] font-normal text-muted">── {d.what}</h3>
        <p className="m-0 mb-[0.5lh] text-bright">{spec.effect}</p>
        {spec.detail ? <div className="mb-[0.5lh] min-w-0">{spec.detail}</div> : null}
        {spec.rules ? (
          <>
            <h3 className="m-0 text-[1em] font-normal text-muted">── {d.rules}</h3>
            <div className="mb-[0.5lh]">{spec.rules}</div>
          </>
        ) : null}
        <Identity actor={actor} className="mb-[0.5lh]" />
        {policy.secret && spec.secret && !done ? (
          <div className="mb-[0.5lh]">
            <label htmlFor={ids.secret} className="block text-muted">
              {d.secretPrompt}: <span className="font-bold text-bright">{spec.secret.name}</span>
            </label>
            <div className="prompt-field">
              <span className="text-pri font-bold" aria-hidden="true">
                &gt;
              </span>
              <input
                id={ids.secret}
                data-autofocus=""
                type="password"
                className="prompt-input"
                value={secret}
                maxLength={512}
                onChange={(e) => setSecret(e.target.value)}
                // Keep password managers away: never offer to save or fill an API key here.
                autoComplete="new-password"
                data-1p-ignore=""
                data-lpignore="true"
                autoCapitalize="none"
                autoCorrect="off"
                spellCheck={false}
                readOnly={phase.s === "pending"}
                aria-describedby={`${ids.secret}-hint`}
                data-testid="secret-input"
              />
            </div>
            <p id={`${ids.secret}-hint`} className="m-0 text-muted">
              {spec.secret.hint} · {d.secretNote}
              {phase.s === "fail" && phase.unknown ? <span className="block text-warn">{d.secretRetype}</span> : null}
            </p>
          </div>
        ) : null}
        {policy.typed && !done ? (
          <div className="mb-[0.5lh]">
            <label htmlFor={ids.typed} className="block text-muted">
              {d.typePrompt}: <span className="font-bold whitespace-nowrap text-bright">{spec.profile}</span>
            </label>
            <div className="prompt-field" data-ok={typedOk ? "true" : undefined}>
              <span className="text-pri font-bold" aria-hidden="true">
                &gt;
              </span>
              <input
                id={ids.typed}
                data-autofocus={policy.secret ? undefined : ""}
                className="prompt-input"
                value={typed}
                onChange={(e) => setTyped(e.target.value)}
                autoComplete="off"
                autoCapitalize="none"
                autoCorrect="off"
                spellCheck={false}
                readOnly={phase.s === "pending"}
                aria-invalid={typed.length > 0 && !typedOk}
                aria-describedby={`${ids.typed}-hint`}
              />
              <span aria-hidden="true" className={typedOk ? "text-profit" : "text-muted"}>
                {typedOk ? "✓" : " "}
              </span>
            </div>
            <p id={`${ids.typed}-hint`} className="m-0 text-warn">
              {typed.length > 0 && !typedOk ? d.typeMismatch : ""}
            </p>
          </div>
        ) : null}
        {policy.typedMode && spec.confirmMode && !done ? (
          <div className="mb-[0.5lh]">
            <label htmlFor={ids.mode} className="block text-muted">
              {d.typeModePrompt}: <span className="font-bold whitespace-nowrap text-bright">{spec.confirmMode}</span>
            </label>
            <div className="prompt-field" data-ok={modeOk ? "true" : undefined}>
              <span className="text-pri font-bold" aria-hidden="true">
                &gt;
              </span>
              <input
                id={ids.mode}
                className="prompt-input"
                value={typedMode}
                onChange={(e) => setTypedMode(e.target.value)}
                autoComplete="off"
                autoCapitalize="none"
                autoCorrect="off"
                spellCheck={false}
                readOnly={phase.s === "pending"}
                aria-invalid={typedMode.length > 0 && !modeOk}
                aria-describedby={`${ids.mode}-hint`}
              />
              <span aria-hidden="true" className={modeOk ? "text-profit" : "text-muted"}>
                {modeOk ? "✓" : " "}
              </span>
            </div>
            <p id={`${ids.mode}-hint`} className="m-0 text-warn">
              {typedMode.length > 0 && !modeOk ? d.typeModeMismatch : ""}
            </p>
          </div>
        ) : null}
        {policy.reason && !done ? (
          <div className="mb-[0.5lh]">
            <label htmlFor={ids.reason} className="block text-muted">
              {d.reason}
            </label>
            <div className="prompt-field">
              <span className="text-pri font-bold" aria-hidden="true">
                &gt;
              </span>
              <input
                id={ids.reason}
                data-autofocus={policy.typed ? undefined : ""}
                className="prompt-input"
                value={reason}
                maxLength={REASON_MAX}
                onChange={(e) => setReason(e.target.value)}
                autoComplete="off"
                readOnly={phase.s === "pending"}
                aria-describedby={`${ids.reason}-hint`}
              />
            </div>
            <p id={`${ids.reason}-hint`} className="m-0 text-muted">
              {d.reasonHint}
            </p>
          </div>
        ) : null}
        <div className="mb-[0.5lh]" aria-live="polite">
          <PhaseLine phase={phase} spec={spec} onRetry={send} retryBlock={block && block !== "pending" ? (block === "secret" ? d.secretRetype : blockText) : null} />
        </div>
        <div className="flex flex-wrap items-center justify-end gap-x-2 gap-y-[0.25lh]">
          {blockText && !done ? (
            <span id={ids.block} className="mr-auto text-muted max-sm:basis-full">
              {blockText}
            </span>
          ) : null}
          <button ref={done ? closeBtn : undefined} type="button" className="btn" onClick={onClose}>
            {done ? d.close : d.cancel} <span className="text-muted max-md:hidden">esc</span>
          </button>
          {!done ? (
            <button
              type="submit"
              className={`btn ${btnClass}`}
              disabled={block !== null}
              aria-describedby={blockText ? ids.block : undefined}
              data-autofocus={!policy.typed && !policy.reason ? "" : undefined}
            >
              {phase.s === "pending" ? d.pending : spec.confirmLabel}
            </button>
          ) : null}
        </div>
      </form>
    </dialog>
  );
}
