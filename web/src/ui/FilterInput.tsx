import { useId } from "react";
import { s } from "../i18n";

interface FilterInputProps {
  value: string;
  onChange: (v: string) => void;
  label: string;
  placeholder?: string;
}

/** `/ filter_` prompt. `/` focuses the first one in the view; Esc clears and leaves it. */
export function FilterInput({ value, onChange, label, placeholder = s.common.filterPlaceholder }: FilterInputProps) {
  const id = useId();
  return (
    <div className="flex min-w-[20ch] flex-1 items-center gap-1 border-b border-line-strong focus-within:border-pri">
      <label htmlFor={id} className="keycap" title={label}>
        /<span className="sr-only">{label}</span>
      </label>
      <input
        id={id}
        data-filter
        type="search"
        className="min-h-[2lh] min-w-0 flex-1 border-0 bg-transparent p-0 font-[inherit] text-bright outline-none placeholder:text-muted focus-visible:outline-none md:min-h-[1.5lh]"
        value={value}
        placeholder={placeholder}
        autoComplete="off"
        spellCheck={false}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            e.preventDefault();
            onChange("");
            (e.target as HTMLInputElement).blur();
          }
        }}
      />
    </div>
  );
}

interface SegProps<T extends string> {
  value: T;
  options: readonly { value: T; label: string }[];
  onChange: (v: T) => void;
  label: string;
}

/** `[semua] lolos  tolak` segmented switch, a radio group under the hood. */
export function Segmented<T extends string>({ value, options, onChange, label }: SegProps<T>) {
  return (
    <div role="radiogroup" aria-label={label} className="flex flex-wrap">
      {options.map((o) => {
        const on = o.value === value;
        return (
          <button
            key={o.value}
            type="button"
            role="radio"
            aria-checked={on}
            onClick={() => onChange(o.value)}
            className={`min-h-[2lh] cursor-pointer border-0 px-1 font-[inherit] md:min-h-[1.5lh] ${on ? "bg-pri font-bold text-[var(--pri-ink)]" : "bg-transparent text-muted hover:text-fg"}`}
          >
            {on ? `[${o.label}]` : ` ${o.label} `}
          </button>
        );
      })}
    </div>
  );
}
