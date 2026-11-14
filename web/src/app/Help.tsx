import { useEffect, useRef } from "react";
import { s } from "../i18n";
import { term } from "../i18n/term";

const ROWS: { group: keyof typeof s.help.groups; keys: string; text: string }[] = [
  { group: "nav", keys: "0 … 9", text: s.help.rows.views },
  { group: "nav", keys: "g + huruf", text: s.help.rows.goto },
  { group: "nav", keys: "p", text: s.help.rows.profile },
  { group: "nav", keys: "[", text: s.help.rows.rail },
  { group: "nav", keys: "F1 … F8", text: term.help.fkeys },
  { group: "nav", keys: "F9 F10", text: term.help.f9f10 },
  { group: "list", keys: "j k ↓ ↑", text: s.help.rows.rows },
  { group: "list", keys: "Enter", text: s.help.rows.open },
  { group: "list", keys: "Home End", text: s.help.rows.ends },
  { group: "list", keys: "/", text: s.help.rows.filter },
  { group: "app", keys: "Ctrl/⌘ K", text: s.help.rows.palette },
  { group: "app", keys: "t", text: s.help.rows.theme },
  { group: "app", keys: "?", text: s.help.rows.help },
  { group: "app", keys: "Shift K", text: s.help.rows.kill },
  { group: "app", keys: "Esc", text: s.help.rows.esc },
];

export function Help({ open, onClose }: { open: boolean; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) d.showModal();
    if (!open && d.open) d.close();
  }, [open]);

  const groups = Object.keys(s.help.groups) as (keyof typeof s.help.groups)[];
  return (
    <dialog
      ref={ref}
      className="tui-dialog"
      aria-labelledby="help-title"
      onClose={onClose}
      onClick={(e) => {
        if (e.target === ref.current) onClose();
      }}
    >
      <div className="pane m-0 border-0">
        <div className="pane-title">
          <h2 id="help-title" className="title-text m-0 text-[1em]">
            {s.help.title}
          </h2>
          <span className="title-aside">esc</span>
        </div>
        {groups.map((g) => (
          <div key={g} className="mb-[0.5lh]">
            <h3 className="m-0 text-[1em] font-normal text-muted">── {s.help.groups[g]}</h3>
            <dl className="m-0 grid grid-cols-[14ch_1fr] gap-x-2">
              {ROWS.filter((r) => r.group === g).map((r) => (
                <div key={r.keys} className="contents">
                  <dt className="keycap">{r.keys}</dt>
                  <dd className="m-0">{r.text}</dd>
                </div>
              ))}
            </dl>
          </div>
        ))}
        <p className="m-0 text-muted">{s.help.touch}</p>
        <div className="mt-[0.5lh] flex justify-end">
          <button type="button" className="btn" onClick={onClose} autoFocus>
            {s.common.close}
          </button>
        </div>
      </div>
    </dialog>
  );
}
