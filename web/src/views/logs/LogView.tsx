import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useCurrentProfile } from "../../app/profile";
import { isTypingTarget } from "../../app/useGlobalKeys";
import { fmt, s } from "../../i18n";
import { u2 } from "../../i18n/u2";
import { BUFFER_LINES, DOM_LINES, isAtBottom, LEVEL_TOGGLES, sourcesOf, toggleOf, visibleLines, type LevelToggle } from "../../lib/logTail";
import { fmtClock, fmtDateTime } from "../../lib/time";
import { FilterInput } from "../../ui/FilterInput";
import { Pane } from "../../ui/Pane";
import { Empty, ErrorState, NotAvailable, Skeleton } from "../../ui/States";
import { ViewTitle } from "../../ui/ViewTitle";
import { POLL_MS, useLogTail, type Line, type LogTail } from "./useLogTail";

const LEVEL_CLASS: Record<LevelToggle, string> = {
  DEBUG: "text-muted",
  INFO: "text-info",
  WARN: "text-warn font-bold",
  ERROR: "text-loss font-bold",
};
const LEVEL_KEY: Record<string, LevelToggle> = { d: "DEBUG", i: "INFO", w: "WARN", e: "ERROR" };
const DEFAULT_LEVELS: readonly LevelToggle[] = ["DEBUG", "INFO", "WARN", "ERROR"];

/** The level word is always printed (5 cells), so the level never depends on colour alone. */
export function levelLabel(level: string | null): string {
  if (!level) return u2.logs.unknownLevel.padEnd(5, " ");
  const l = level.toUpperCase();
  return (l === "WARNING" ? "WARN" : l === "CRITICAL" ? "CRIT" : l).padEnd(5, " ");
}

/** Logger names grouped to their first two segments (`taos.risk`) for the source filter. */
export function sourceOptions(lines: readonly Line[]): string[] {
  const prefixes = new Set(sourcesOf(lines).filter(Boolean).map((src) => src.split(".").slice(0, 2).join(".")));
  return [...prefixes].sort();
}

const LogRow = memo(function LogRow({ l }: { l: Line }) {
  const lvl = toggleOf(l.level);
  const detailLines = l.detail ? l.detail.split("\n").length : 0;
  return (
    <div className="logline" data-level={lvl}>
      {l.ts ? (
        <time dateTime={l.ts} title={`${fmtDateTime(l.ts, true)} WIB`} className="text-muted">
          {fmtClock(l.ts)}
        </time>
      ) : (
        <span className="text-muted">{u2.logs.noTime}</span>
      )}
      <span className={LEVEL_CLASS[lvl]}>{levelLabel(l.level)}</span>
      <span className="logline-msg">
        {l.source ? <span className="logline-src">{l.source} </span> : null}
        <span className={lvl === "ERROR" ? "text-bright" : lvl === "DEBUG" ? "text-muted" : "text-fg"}>{l.message}</span>
        {l.session ? <span className="text-muted"> [{u2.logs.session} {l.session.slice(0, 8)}]</span> : null}
        {l.truncated ? <span className="tag tag-skip"> [{u2.logs.truncated}]</span> : null}
        {l.detail ? (
          <details className="text-muted">
            <summary className="cursor-pointer">{fmt(u2.logs.traceback, { n: detailLines })}</summary>
            <span className="block whitespace-pre-wrap">{l.detail}</span>
          </details>
        ) : null}
      </span>
    </div>
  );
});

function LevelToggles({ levels, onToggle }: { levels: ReadonlySet<LevelToggle>; onToggle: (l: LevelToggle) => void }) {
  return (
    <div role="group" aria-label={u2.logs.levels} className="flex flex-wrap gap-x-1">
      {LEVEL_TOGGLES.map((l) => {
        const on = levels.has(l);
        return (
          <button
            key={l}
            type="button"
            aria-pressed={on}
            title={l === "DEBUG" ? u2.logs.debugNote : undefined}
            onClick={() => onToggle(l)}
            className={`min-h-[2lh] cursor-pointer border-0 bg-transparent px-[0.5ch] font-[inherit] md:min-h-[1.5lh] ${on ? LEVEL_CLASS[l] : "text-muted line-through"}`}
          >
            <span aria-hidden="true">{on ? "[x]" : "[ ]"}</span> {l}
          </button>
        );
      })}
    </div>
  );
}

function useLogKeys(actions: { follow: () => void; end: () => void; level: (l: LevelToggle) => void }) {
  const ref = useRef(actions);
  useEffect(() => {
    ref.current = actions;
  });
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return;
      if (isTypingTarget(e.target) || document.querySelector("dialog[open]")) return;
      const level = LEVEL_KEY[e.key];
      if (e.key === "f") ref.current.follow();
      else if (e.key === "G") ref.current.end();
      else if (level) ref.current.level(level);
      else return;
      e.preventDefault();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}

function TailStatus({ tail }: { tail: LogTail }) {
  if (tail.state.paused) {
    return (
      <span>
        <span className="tag tag-warn">[{u2.logs.paused}]</span> {fmt(u2.logs.held, { n: tail.state.held.length })}
      </span>
    );
  }
  if (tail.transport === "polling") {
    return (
      <span>
        <span className="tag tag-warn">[{u2.logs.polling}]</span> {fmt(u2.logs.viaPoll, { s: POLL_MS / 1000 })}
      </span>
    );
  }
  if (tail.transport === "connecting") return <span className="tag tag-info">[{u2.logs.connecting}]</span>;
  return (
    <span>
      <span className="tag tag-ok">[{u2.logs.live}]</span> {u2.logs.viaStream}
    </span>
  );
}

function Notices({ tail }: { tail: LogTail }) {
  const n = tail.notices;
  if (!n.dropped && !n.rotatedAt) return null;
  return (
    <div className="mb-[0.25lh] flex flex-wrap items-center gap-x-2">
      {n.dropped ? (
        <>
          <span className="tag tag-warn">[WARN]</span>
          <span>{u2.logs.dropped}</span>
          <button type="button" className="btn" onClick={tail.reload}>
            {u2.logs.reload}
          </button>
        </>
      ) : null}
      {n.rotatedAt ? <span className="text-info">{fmt(u2.logs.rotated, { at: fmtClock(new Date(n.rotatedAt).toISOString()) })}</span> : null}
    </div>
  );
}

function Older({ tail }: { tail: LogTail }) {
  const n = tail.notices;
  if (n.olderExpired) return <p className="m-0 px-[0.5ch] text-muted">{u2.logs.olderExpired}</p>;
  if (!n.olderCursor) return <p className="m-0 px-[0.5ch] text-muted">── {u2.logs.olderEnd}</p>;
  if (tail.state.lines.length >= BUFFER_LINES) return <p className="m-0 px-[0.5ch] text-muted">{fmt(u2.logs.bufferFull, { max: BUFFER_LINES })}</p>;
  return (
    <div className="px-[0.5ch]">
      <button type="button" className="btn" onClick={tail.loadOlder} disabled={n.loadingOlder}>
        ↑ {n.loadingOlder ? `${s.common.loading}…` : u2.logs.older}
      </button>
    </div>
  );
}

function Tail({ profile, onReload }: { profile: string; onReload: () => void }) {
  const tail = useLogTail(profile, onReload);
  const { state, scrolled, pause, resume } = tail;
  const [levels, setLevels] = useState<ReadonlySet<LevelToggle>>(() => new Set(DEFAULT_LEVELS));
  const [source, setSource] = useState("");
  const [text, setText] = useState("");
  const box = useRef<HTMLDivElement>(null);
  const filter = useMemo(() => ({ levels, source, text }), [levels, source, text]);
  const { rows, hidden } = useMemo(() => visibleLines(state.lines, filter, DOM_LINES), [state.lines, filter]);
  const sources = useMemo(() => sourceOptions(state.lines), [state.lines]);

  const toBottom = useCallback(() => {
    const el = box.current;
    if (el) el.scrollTop = el.scrollHeight;
    scrolled(true);
  }, [scrolled]);
  // tail -f: stay pinned to the newest line unless the operator scrolled up.
  useLayoutEffect(() => {
    const el = box.current;
    if (el && state.atBottom) el.scrollTop = el.scrollHeight;
  }, [rows, state.atBottom, tail.loaded]);

  const toggleLevel = useCallback(
    (l: LevelToggle) =>
      setLevels((prev) => {
        const next = new Set(prev);
        if (next.has(l)) next.delete(l);
        else next.add(l);
        return next;
      }),
    [],
  );
  const follow = state.paused ? resume : pause;
  useLogKeys({ follow, end: toBottom, level: toggleLevel });
  const available = tail.notices.available;

  return (
    <Pane title={u2.logs.pane} id="log" aside={<TailStatus tail={tail} />}>
      <div className="mb-[0.25lh] flex flex-wrap items-center gap-x-2 gap-y-[0.25lh]">
        <LevelToggles levels={levels} onToggle={toggleLevel} />
        <label className="flex items-center gap-1">
          <span className="text-muted">{u2.logs.source}</span>
          <select className="tui-input max-w-[22ch]" value={source} onChange={(e) => setSource(e.target.value)}>
            <option value="">{u2.logs.allSources}</option>
            {sources.map((src) => (
              <option key={src} value={src}>
                {src}
              </option>
            ))}
          </select>
        </label>
        <FilterInput value={text} onChange={setText} label={u2.logs.filter} placeholder={u2.logs.placeholder} />
        <button type="button" className={`btn ${state.paused ? "btn-pri" : ""}`} onClick={follow} aria-pressed={state.paused}>
          <span className={state.paused ? "font-bold" : "keycap"}>f</span> {state.paused ? `▶ ${u2.logs.resume}` : `❚❚ ${u2.logs.pause}`}
        </button>
      </div>
      <Notices tail={tail} />
      {!tail.loaded ? <Skeleton lines={8} width={80} /> : null}
      {tail.error ? <ErrorState error={tail.error} onRetry={tail.reload} /> : null}
      {tail.loaded && !available ? <NotAvailable>{u2.logs.na}</NotAvailable> : null}
      {tail.loaded && available && !(tail.error && state.lines.length === 0) ? (
        <div ref={box} className="logbox" role="log" aria-live="off" aria-label={u2.logs.pane} tabIndex={0} onScroll={(e) => scrolled(isAtBottom(e.currentTarget))}>
          {hidden > 0 ? <p className="m-0 px-[0.5ch] text-muted">{fmt(u2.logs.hiddenOlder, { n: hidden, max: DOM_LINES })}</p> : <Older tail={tail} />}
          {rows.length === 0 ? (
            <div className="px-[0.5ch]">
              <Empty>{state.lines.length === 0 ? u2.logs.empty : u2.logs.filteredEmpty}</Empty>
            </div>
          ) : null}
          {rows.map((l) => (
            <LogRow key={l.id} l={l} />
          ))}
          {state.unseen > 0 ? (
            <div className="log-jump">
              <button type="button" className="btn btn-pri" onClick={toBottom}>
                ↓ {fmt(u2.logs.newLines, { n: state.unseen })}<span className="max-md:hidden"> · G {u2.logs.jump}</span>
              </button>
            </div>
          ) : null}
        </div>
      ) : null}
      <div className="mt-[0.25lh] flex flex-wrap justify-between gap-x-2 text-muted">
        <span role="status">
          {fmt(u2.logs.shown, { n: rows.length, total: state.lines.length })}
          {state.dropped > 0 ? ` · ${fmt(u2.logs.bufferFull, { max: BUFFER_LINES })}` : ""}
        </span>
        <span className="max-md:hidden">{u2.logs.keys}</span>
      </div>
      <p className="m-0 mt-[0.25lh] text-muted">
        <span aria-hidden="true">※ </span>
        {fmt(u2.logs.journald, { profile })} {u2.logs.debugNote}
      </p>
    </Pane>
  );
}

export default function LogView() {
  const { current } = useCurrentProfile();
  const [generation, setGeneration] = useState(0);
  return (
    <div className="flex flex-col gap-[0.25lh]">
      <ViewTitle title={u2.logs.title} crumbs={current ? [current] : []} aside={<span>{u2.logs.wib}</span>} />
      {current ? <Tail key={`${current}-${generation}`} profile={current} onReload={() => setGeneration((g) => g + 1)} /> : <Empty>{s.overview.noProfiles}</Empty>}
    </div>
  );
}
