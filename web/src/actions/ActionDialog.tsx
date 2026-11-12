import { useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router";
import { fmt } from "../i18n";
import { cannotActText, errorText, outcomeText, u3 } from "../i18n/u3";
import { ACTION_POLICY, confirmFields, confirmMatches, REASON_MAX, REASON_MIN, submitBlock } from "../lib/confirm";
import { Identity } from "./Identity";
import { useActor } from "./actor";
import type { ActionSpec, Outcome } from "./spec";
import { useActionRunner, type Phase } from "./useActionRunner";

const d = u3.dialog;

export function auditHref(profile: string, audit: { id: string } | null): string {
  return `/audit/${encodeURIComponent(profile)}${audit ? `?id=${encodeURIComponent(audit.id)}` : ""}`;
}

function LiveBand({ mode }: { mode: ActionSpec["mode"] }) {
  if (mode !== "live" && mode !== "live_micro") return null;
  return (
    <p className={`m-0 mb-[0.5lh] px-1 font-bold ${mode === "live" ? "tag-danger" : "tag-warn"}`} role="note" data-testid="live-band">
      [{mode.toUpperCase()}] {mode === "live" ? d.liveWarn : d.liveMicroWarn}
    </p>
  );
}

function PhaseLine({ phase, spec, onRetry }: { phase: Phase; spec: ActionSpec; onRetry: () => void }) {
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
          <span className="tag tag-ok">[ OK ]</span> <span className="text-bright">{outcomeText(r.code)}</span>
        </p>
        {r.replayed ? <p className="m-0 text-muted">{d.replayed}</p> : null}
        {r.audit ? (
          <p className="m-0 text-muted">
            audit {r.audit.id} ·{" "}
            <Link to={auditHref(spec.profile, r.audit)} className="text-pri">
              {d.audit} →
            </Link>
          </p>
        ) : null}
      </div>
    );
  }
  return (
    <div>
      <p className="m-0" data-testid="outcome">
        <span className="tag tag-fail">[FAIL]</span> <span className="text-bright">{errorText(phase.error.code)}</span>
      </p>
      {phase.unknown ? (
        <>
          <p className="m-0 text-warn">{d.retryNote}</p>
          <button type="button" className="btn mt-[0.25lh]" onClick={onRetry}>
            {d.retry}
          </button>
        </>
      ) : null}
    </div>
  );
}

interface Props {
  spec: ActionSpec;
  onClose: () => void;
  onOutcome: (o: Outcome) => void;
}

/**
 * Terminal-style confirmation. Opens as a modal <dialog> (focus trap, Esc = cancel). States
 * profile, venue, mode and what will happen; asks for the profile name and/or a reason where
 * the policy says so; sends once per opening (see useActionRunner); shows the outcome in place.
 */
export function ActionDialog({ spec, onClose, onOutcome }: Props) {
  const ref = useRef<HTMLDialogElement>(null);
  const closeBtn = useRef<HTMLButtonElement>(null);
  const actor = useActor();
  const policy = ACTION_POLICY[spec.kind];
  const [typed, setTyped] = useState("");
  const [reason, setReason] = useState("");
  const runner = useActionRunner(spec.run, spec.invalidate);
  const ids = { title: useId(), typed: useId(), reason: useId(), block: useId() };

  useEffect(() => {
    const dialog = ref.current;
    if (dialog && !dialog.open) dialog.showModal();
    dialog?.querySelector<HTMLElement>("[data-autofocus]")?.focus();
  }, []);

  const phase = runner.phase;
  useEffect(() => {
    if (phase.s === "ok" || (phase.s === "fail" && !phase.unknown)) {
      const ok = phase.s === "ok";
      onOutcome({
        ok,
        profile: spec.profile,
        title: spec.title,
        code: ok ? phase.result.code : phase.error.code,
        text: ok ? outcomeText(phase.result.code) : errorText(phase.error.code),
        audit: ok ? phase.result.audit : null,
        at: Date.now(),
      });
      if (ok) {
        spec.onDone?.(phase.result);
        closeBtn.current?.focus();
      }
    }
    // Report each settled phase once; spec/onOutcome identity changes must not re-report.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [phase]);

  const block = spec.blockedBy
    ? "rule"
    : submitBlock({ kind: spec.kind, profile: spec.profile, typed, reason, pending: phase.s === "pending", canAct: actor.canAct, done: phase.s === "ok" });
  const send = () => {
    if (block) return;
    void runner.send(confirmFields(spec.kind, spec.profile, reason));
  };
  const danger = policy.risk === "reduce" ? "btn-danger" : policy.risk === "increase" ? "btn-warn" : "btn-pri";
  const blockText = block === "rule" ? (spec.blockedBy ?? "") : block === "cannot_act" ? cannotActText(actor.reasonCode) : block ? (d.block[block] ?? "") : "";
  const typedOk = confirmMatches(typed, spec.profile);
  // The first interactive field gets focus on open: typed name, else reason, else the button.
  const focusTyped = policy.typed;
  const focusReason = !policy.typed && policy.reason !== "none";

  return (
    <dialog
      ref={ref}
      className="tui-dialog action-dialog"
      data-risk={policy.risk}
      data-kind={spec.kind}
      aria-labelledby={ids.title}
      onClose={onClose}
      onCancel={(e) => {
        // Esc always cancels, even while pending (the request is not aborted; its outcome still
        // reaches the outcome line under the status bar).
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
        <LiveBand mode={spec.mode} />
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
        {spec.rules ? (
          <>
            <h3 className="m-0 text-[1em] font-normal text-muted">── {d.rules}</h3>
            <div className="mb-[0.5lh]">{spec.rules}</div>
          </>
        ) : null}
        <Identity actor={actor} className="mb-[0.5lh]" />
        {policy.typed && phase.s !== "ok" ? (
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
                data-autofocus={focusTyped ? "" : undefined}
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
            <p id={`${ids.typed}-hint`} className={`m-0 ${typed.length > 0 && !typedOk ? "text-warn" : "text-muted"}`}>
              {typed.length > 0 && !typedOk ? d.typeMismatch : typedOk ? "" : fmt(d.typeHint, { profile: spec.profile })}
            </p>
          </div>
        ) : null}
        {policy.reason !== "none" && phase.s !== "ok" ? (
          <div className="mb-[0.5lh]">
            <label htmlFor={ids.reason} className="block text-muted">
              {policy.reason === "required" ? d.reason : d.reasonOptional}
            </label>
            <div className="prompt-field">
              <span className="text-pri font-bold" aria-hidden="true">
                &gt;
              </span>
              <input
                id={ids.reason}
                data-autofocus={focusReason ? "" : undefined}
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
              {policy.reason === "required" ? fmt(d.reasonHint, { min: REASON_MIN }) : d.reasonHintOptional}
            </p>
          </div>
        ) : null}
        <div className="mb-[0.5lh]" aria-live="polite">
          <PhaseLine phase={phase} spec={spec} onRetry={send} />
        </div>
        <div className="flex flex-wrap items-center justify-end gap-x-2 gap-y-[0.25lh]">
          {blockText && phase.s !== "ok" ? (
            <span id={ids.block} className="mr-auto text-muted">
              {blockText}
            </span>
          ) : null}
          <button ref={phase.s === "ok" ? closeBtn : undefined} type="button" className="btn" onClick={onClose}>
            {phase.s === "ok" ? d.close : d.cancel} <span className="text-muted max-md:hidden">esc</span>
          </button>
          {phase.s !== "ok" ? (
            <button
              type="submit"
              className={`btn ${danger}`}
              disabled={block !== null}
              aria-describedby={blockText ? ids.block : undefined}
              data-autofocus={!focusTyped && !focusReason ? "" : undefined}
            >
              {phase.s === "pending" ? d.pending : spec.confirmLabel}
            </button>
          ) : null}
        </div>
      </form>
    </dialog>
  );
}
