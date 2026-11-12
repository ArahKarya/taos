import { forwardRef, useImperativeHandle, useRef, type KeyboardEvent } from "react";
import type { ValidateError } from "../../../api/typesU4";
import { fmt } from "../../../i18n";
import { u4s, validationCodeText } from "../../../i18n/u4strategy";
import { lineCount } from "../../../lib/editor";

export interface CodeEditorHandle {
  /** Puts the caret at the start of a 1-based line and scrolls it into view. */
  jumpTo: (line: number) => void;
}

interface Props {
  id: string;
  label: string;
  value: string;
  onChange: (text: string) => void;
  readOnly: boolean;
  errors: ReadonlyMap<number, ValidateError[]>;
  onSave?: () => void;
  describedBy?: string;
}

const INDENT = "  ";

/**
 * Monospace editor: a plain textarea (no wrapping, so a line on screen is a line in the file)
 * with a line-number gutter that scrolls with it. Lines with validation errors get a `!` mark in
 * the gutter and a title with the messages. Tab inserts two spaces; Esc leaves the field so the
 * keyboard is never trapped; Ctrl/⌘ S saves.
 */
export const CodeEditor = forwardRef<CodeEditorHandle, Props>(function CodeEditor({ id, label, value, onChange, readOnly, errors, onSave, describedBy }, ref) {
  const area = useRef<HTMLTextAreaElement>(null);
  const gutter = useRef<HTMLDivElement>(null);
  const n = lineCount(value);

  useImperativeHandle(ref, () => ({
    jumpTo: (line: number) => {
      const ta = area.current;
      if (!ta) return;
      const lines = ta.value.split("\n");
      const pos = lines.slice(0, Math.max(0, line - 1)).reduce((acc, l) => acc + l.length + 1, 0);
      ta.focus();
      ta.setSelectionRange(pos, pos);
      // Line height in pixels from a gutter row (same font and line height as the textarea).
      const lh = gutter.current?.querySelector("[data-line]")?.getBoundingClientRect().height || 20;
      ta.scrollTop = Math.max(0, (line - 3) * lh);
    },
  }));

  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      onSave?.();
      return;
    }
    if (e.key === "Escape") {
      e.currentTarget.blur();
      return;
    }
    if (e.key !== "Tab" || readOnly || e.shiftKey || e.altKey || e.ctrlKey || e.metaKey) return;
    e.preventDefault();
    const ta = e.currentTarget;
    const { selectionStart: a, selectionEnd: b } = ta;
    const next = `${value.slice(0, a)}${INDENT}${value.slice(b)}`;
    onChange(next);
    requestAnimationFrame(() => ta.setSelectionRange(a + INDENT.length, a + INDENT.length));
  };

  return (
    <div className="code-editor" data-readonly={readOnly ? "true" : undefined}>
      <div ref={gutter} className="code-gutter" aria-hidden="true">
        {Array.from({ length: n }, (_, i) => {
          const errs = errors.get(i + 1);
          return (
            <div key={i} className={errs ? "code-line-bad" : undefined} title={errs ? errs.map((e) => `${validationCodeText(e.code)}: ${e.message}`).join("\n") : undefined} data-line={i + 1}>
              <span className="code-mark">{errs ? "!" : " "}</span>
              {i + 1}
            </div>
          );
        })}
      </div>
      <textarea
        ref={area}
        id={id}
        aria-label={label}
        aria-describedby={describedBy}
        className="code-area"
        value={value}
        readOnly={readOnly}
        wrap="off"
        spellCheck={false}
        autoCapitalize="none"
        autoCorrect="off"
        autoComplete="off"
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={onKey}
        onScroll={(e) => {
          if (gutter.current) gutter.current.scrollTop = e.currentTarget.scrollTop;
        }}
        data-testid="code-area"
      />
      <span className="sr-only">{fmt(u4s.editor.keys, {})}</span>
    </div>
  );
});
