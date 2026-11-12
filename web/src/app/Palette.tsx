import { useEffect, useId, useMemo, useRef, useState } from "react";
import { s } from "../i18n";
import { filterCommands, type Command } from "./commands";

interface PaletteProps {
  open: boolean;
  initialQuery?: string;
  commands: readonly Command[];
  onClose: () => void;
}

/** Command palette styled as a prompt: `> _`. Native <dialog> gives focus trapping and Esc. */
export function Palette({ open, initialQuery = "", commands, onClose }: PaletteProps) {
  const ref = useRef<HTMLDialogElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState(initialQuery);
  const [active, setActive] = useState(0);
  const listId = useId();
  const results = useMemo(() => filterCommands(commands, query), [commands, query]);

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (open && !dialog.open) {
      setQuery(initialQuery);
      setActive(0);
      dialog.showModal();
      inputRef.current?.focus();
    } else if (!open && dialog.open) {
      dialog.close();
    }
  }, [open, initialQuery]);

  const run = (cmd: Command | undefined) => {
    if (!cmd) return;
    onClose();
    cmd.run();
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown" || (e.ctrlKey && e.key === "n")) {
      e.preventDefault();
      setActive((i) => Math.min(i + 1, results.length - 1));
    } else if (e.key === "ArrowUp" || (e.ctrlKey && e.key === "p")) {
      e.preventDefault();
      setActive((i) => Math.max(i - 1, 0));
    } else if (e.key === "Enter") {
      e.preventDefault();
      run(results[active]);
    }
  };

  const activeId = results[active] ? `${listId}-${results[active].id}` : undefined;

  return (
    <dialog
      ref={ref}
      className="tui-dialog"
      aria-label={s.palette.title}
      onClose={onClose}
      onClick={(e) => {
        if (e.target === ref.current) onClose();
      }}
    >
      <div className="pane m-0 border-0">
        <div className="pane-title">
          <span className="title-text">{s.palette.title}</span>
          <span className="title-aside">esc</span>
        </div>
        <label className="flex items-center gap-1 border-b border-line pb-[0.25lh] focus-within:border-pri">
          <span className="text-pri font-bold" aria-hidden="true">
            &gt;
          </span>
          <span className="sr-only">{s.palette.placeholder}</span>
          <input
            ref={inputRef}
            className="min-w-0 flex-1 border-0 bg-transparent p-0 font-[inherit] text-bright caret-[var(--pri)] outline-none focus-visible:outline-none"
            value={query}
            placeholder={s.palette.placeholder}
            onChange={(e) => {
              setQuery(e.target.value);
              setActive(0);
            }}
            onKeyDown={onKeyDown}
            role="combobox"
            aria-expanded="true"
            aria-controls={listId}
            aria-activedescendant={activeId}
            autoComplete="off"
            spellCheck={false}
          />
        </label>
        <ul id={listId} role="listbox" className="m-0 max-h-[50vh] list-none overflow-y-auto p-0 pt-[0.25lh]">
          {results.length === 0 ? <li className="text-muted">{s.palette.empty}</li> : null}
          {results.map((cmd, i) => (
            <li
              key={cmd.id}
              id={`${listId}-${cmd.id}`}
              role="option"
              aria-selected={i === active}
              className={`flex min-h-[2lh] cursor-pointer items-center gap-2 px-1 sm:min-h-0 ${i === active ? "bg-pri text-[var(--pri-ink)]" : ""}`}
              onMouseEnter={() => setActive(i)}
              onClick={() => run(cmd)}
            >
              <span className={`w-[10ch] shrink-0 ${i === active ? "" : "text-muted"}`}>{cmd.group}</span>
              <span className="min-w-0 flex-1 truncate">{cmd.label}</span>
              {cmd.hint ? <span className={i === active ? "" : "text-muted"}>{cmd.hint}</span> : null}
            </li>
          ))}
        </ul>
      </div>
    </dialog>
  );
}
