import { useId, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { useActions } from "../../../actions/ActionsProvider";
import { useActor } from "../../../actions/actor";
import { Identity } from "../../../actions/Identity";
import type { ApiError } from "../../../api/client";
import { lastValidation, useLiveValidation, useSource, useVersion } from "../../../api/queriesU4strategy";
import type { StrategySource } from "../../../api/typesU4";
import { fmt } from "../../../i18n";
import { cannotActText } from "../../../i18n/u3";
import { modeNotice, u4s } from "../../../i18n/u4strategy";
import { errorsByLine, lineCount, MAX_SKILL_BYTES, shortSha, utf8Bytes } from "../../../lib/editor";
import { fmtDateTime } from "../../../lib/time";
import { Pane } from "../../../ui/Pane";
import { ErrorState, Skeleton } from "../../../ui/States";
import { Tag } from "../../../ui/Tag";
import { strategyHref } from "../bits";
import { CodeEditor, type CodeEditorHandle } from "./CodeEditor";
import { LifecycleButtons } from "./LifecycleButtons";
import { saveSpec, type Ctx } from "./specs";
import { ValidationPanel } from "./ValidationPanel";

function Notices({ src, profile }: { src: StrategySource; profile: string }) {
  return (
    <div className="flex flex-col gap-[0.15lh]" data-testid="edit-mode">
      <p className={`m-0 ${src.edit_mode === "staged" ? "text-warn" : src.edit_mode === "refused" ? "text-loss" : "text-muted"}`}>
        <Tag kind={src.edit_mode === "file" ? "info" : src.edit_mode === "staged" ? "warn" : "off"} label={src.edit_mode === "staged" ? "TAHAP" : src.edit_mode === "file" ? "DRAF" : "BACA"} /> {modeNotice(src.edit_mode, src.status, src.edit_reason)}
      </p>
      {src.staged ? (
        <p className="m-0 text-info">
          {fmt(u4s.stagedExists, { id: src.staged.version_id, at: fmtDateTime(src.staged.created_at), who: src.staged.login ?? "-" })}{" "}
          <Link to={`${strategyHref(profile, src.name, "edit")}?dari=${src.staged.version_id}`} className="text-pri">
            {u4s.versionsPane.restore}
          </Link>
        </p>
      ) : null}
      {src.parse_error ? <p className="m-0 text-loss [overflow-wrap:anywhere]">{fmt(u4s.parseError, { msg: src.parse_error })}</p> : null}
      {src.review_required ? <p className="m-0 text-warn">{u4s.review.required}</p> : null}
      {src.review ? <p className="m-0 text-muted">{fmt(src.review.matches_file ? u4s.review.matches : u4s.review.stale, { prefix: src.review.sha256_prefix })}</p> : null}
    </div>
  );
}

function StaleBanner({ onReload, base }: { onReload: () => void; base: string | null }) {
  return (
    <div role="alert" className="border border-warn px-1" data-testid="stale-banner">
      <p className="m-0 font-bold text-warn">{u4s.stale.title}</p>
      <p className="m-0">{u4s.stale.body}</p>
      {base ? <p className="m-0 text-muted">{fmt(u4s.stale.reloaded, { sha: shortSha(base) })}</p> : null}
      <button type="button" className="btn mt-[0.25lh]" onClick={onReload}>
        {u4s.actions.reload}
      </button>
    </div>
  );
}

/** One editing session: text and its base live only here (nothing in storage). */
function Session({ c, src, refetch }: { c: Ctx; src: StrategySource; refetch: () => Promise<StrategySource | null> }) {
  const [search] = useSearchParams();
  const from = Number(search.get("dari")) || null;
  const fromVersion = useVersion(c.profile, c.name, from);
  const [text, setText] = useState(src.content ?? "");
  const [saved, setSaved] = useState(src.content ?? "");
  const [baseSha, setBaseSha] = useState(src.sha256);
  const [loadedFrom, setLoadedFrom] = useState<number | null>(null);
  const [stale, setStale] = useState<{ reloaded: string | null } | null>(null);
  const editor = useRef<CodeEditorHandle>(null);
  const actions = useActions();
  const actor = useActor(c.profile);
  const ids = { area: useId(), val: useId() };

  // `?dari=<id>`: an older version's exact text goes into the editor once (saved like any edit).
  const fromContent = fromVersion.data?.data.content;
  if (from !== null && loadedFrom !== from && typeof fromContent === "string") {
    setText(fromContent);
    setLoadedFrom(from);
  }

  // The file changed under a clean editor (activation, archive, another device): follow it. A
  // dirty editor keeps the operator's text; the daemon's compare-and-swap catches the conflict.
  const [seenSha, setSeenSha] = useState(src.sha256);
  if (src.sha256 !== seenSha) {
    setSeenSha(src.sha256);
    if (text === saved && src.sha256 !== baseSha && src.content !== null) {
      setText(src.content);
      setSaved(src.content);
      setBaseSha(src.sha256);
    }
  }

  const readOnly = src.edit_mode === "refused" || src.content === null;
  const validation = useLiveValidation(c.profile, c.name, readOnly ? null : text);
  const v = lastValidation(validation);
  const lines = lineCount(text);
  const marks = useMemo(() => errorsByLine(v?.errors ?? [], lines), [v, lines]);
  const bytes = utf8Bytes(text);
  const dirty = text !== saved;
  const held = v && !v.valid && validation.s === "done" ? u4s.actions.invalidHold : null;

  const save = () => {
    if (readOnly || !dirty) return;
    actions.open(
      saveSpec(c, {
        content: text,
        baseSha,
        staged: src.edit_mode === "staged",
        validation: validation.s === "done" ? validation.v : null,
        held,
        onDone: (r) => {
          setSaved(text);
          if (r.result.mode === "file" && typeof r.result.sha256 === "string") setBaseSha(r.result.sha256);
          setStale(null);
        },
        onFail: (e: ApiError) => {
          if (e.details?.result_code === "base_changed") setStale({ reloaded: null });
        },
      }),
    );
  };
  const reload = async () => {
    const fresh = await refetch();
    if (!fresh) return;
    setBaseSha(fresh.sha256);
    setSaved(fresh.content ?? "");
    setStale({ reloaded: fresh.sha256 });
  };

  return (
    <div className="flex flex-col gap-[0.25lh]">
      <Notices src={src} profile={c.profile} />
      {stale ? <StaleBanner onReload={() => void reload()} base={stale.reloaded} /> : null}
      <Pane
        title={u4s.editor.pane}
        id="editor"
        aside={
          <span className={bytes > MAX_SKILL_BYTES ? "text-loss" : dirty ? "text-warn" : "text-muted"}>
            {fmt(u4s.editor.lines, { n: lines, bytes })} · {bytes > MAX_SKILL_BYTES ? u4s.editor.tooBig : dirty ? u4s.editor.dirty : u4s.editor.clean}
          </span>
        }
      >
        {loadedFrom !== null ? <p className="m-0 text-info">{fmt(u4s.editor.loadedFrom, { id: loadedFrom })}</p> : null}
        <CodeEditor ref={editor} id={ids.area} label={fmt(u4s.editor.label, { name: c.name })} value={text} onChange={setText} readOnly={readOnly} errors={marks.byLine} onSave={save} describedBy={ids.val} />
        <p className="m-0 text-muted max-md:hidden">{u4s.editor.keys}</p>
        <div className="mt-[0.25lh] flex flex-wrap items-center gap-x-2 gap-y-[0.25lh]">
          <button type="button" className="btn btn-pri" disabled={readOnly || !dirty || !actor.canAct} onClick={save}>
            {u4s.actions.save}…
          </button>
          <button type="button" className="btn" disabled={!dirty || readOnly} onClick={() => setText(saved)}>
            {u4s.actions.discard}
          </button>
          {!actor.canAct ? <span className="text-muted">{cannotActText(actor.reasonCode)}</span> : null}
        </div>
      </Pane>
      <Pane title={u4s.validation.pane} id="validation">
        <ValidationPanel state={validation} id={ids.val} onJump={(n) => editor.current?.jumpTo(n)} />
      </Pane>
      <Pane title={u4s.actions.activate} id="lifecycle">
        <LifecycleButtons c={c} source={src} actor={actor} dirty={dirty} />
        <Identity actor={actor} className="mt-[0.25lh]" />
      </Pane>
    </div>
  );
}

export function EditTab({ c }: { c: Omit<Ctx, "status"> }) {
  const q = useSource(c.profile, c.name);
  if (q.isPending) return <Skeleton lines={12} width={60} />;
  if (q.error || !q.data) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />;
  const src = q.data.data;
  const refetch = async () => (await q.refetch()).data?.data ?? null;
  // Keyed by name only: refetches after a save must not reset the text being edited.
  return <Session key={c.name} c={{ ...c, status: src.status }} src={src} refetch={refetch} />;
}
