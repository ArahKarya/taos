import { useId } from "react";
import type { SettingsField } from "../../api/typesU4";
import { fieldLabel, parseErrorText, u4, unitText } from "../../i18n/u4settings";
import { classify, parseInput, valueText, type DraftValue } from "../../lib/settings";

const f = u4.field;

const DIRECTION_TEXT: Record<string, string> = {
  higher_loosens: `▲ ${f.loosensUp}`,
  lower_loosens: `▼ ${f.loosensDown}`,
  false_loosens: `○ ${f.loosensFalse}`,
  true_loosens: `● ${f.loosensTrue}`,
  add_loosens: `+ ${f.loosensAdd}`,
  order_loosens: `→ ${f.loosensOrder}`,
  neutral: `· ${f.neutral}`,
};

const DIR_TAG: Record<string, [string, string]> = {
  tightens: ["tag-ok", "KETAT"],
  loosens: ["tag-warn", "LONGGAR"],
  neutral: ["tag-info", "NETRAL"],
};

interface Props {
  field: SettingsField;
  draft: DraftValue | undefined;
  delayApplies: boolean;
  disabled: boolean;
  onChange: (path: string, value: DraftValue) => void;
  onReset: (path: string) => void;
}

function textOf(v: DraftValue | undefined, field: SettingsField): string {
  if (v === undefined) return Array.isArray(field.value) ? field.value.join(", ") : field.value === null ? "" : String(field.value);
  return Array.isArray(v) ? v.join(", ") : String(v);
}

function Input({ field, draft, disabled, onChange, id, describedBy }: Omit<Props, "onReset" | "delayApplies"> & { id: string; describedBy: string }) {
  if (field.kind === "bool") {
    const checked = draft === undefined ? field.value === true : draft === true;
    return (
      <label htmlFor={id} className="inline-flex cursor-pointer items-center gap-1">
        <input id={id} type="checkbox" className="tui-check" checked={checked} disabled={disabled} onChange={(e) => onChange(field.path, e.target.checked)} aria-describedby={describedBy} />
        <span className={checked ? "text-bright" : "text-muted"}>{checked ? f.on : f.off}</span>
      </label>
    );
  }
  if (field.kind === "enum") {
    return (
      <select id={id} className="tui-input" value={textOf(draft, field)} disabled={disabled} onChange={(e) => onChange(field.path, e.target.value)} aria-describedby={describedBy}>
        {(field.choices ?? []).map((c) => (
          <option key={c} value={c}>
            {c}
          </option>
        ))}
      </select>
    );
  }
  const numeric = field.kind === "decimal" || field.kind === "int";
  return (
    <input
      id={id}
      className={`tui-input settings-input ${field.kind === "symbols" ? "settings-input-wide" : ""}`}
      value={textOf(draft, field)}
      disabled={disabled}
      inputMode={field.kind === "int" ? "numeric" : numeric ? "decimal" : undefined}
      placeholder={field.kind === "time" ? "HH:MM" : undefined}
      autoComplete="off"
      spellCheck={false}
      onChange={(e) => onChange(field.path, e.target.value)}
      aria-describedby={describedBy}
    />
  );
}

/** One editable field: label, input by kind, unit, range, default, direction, and its pending change. */
export function FieldRow({ field, draft, delayApplies, disabled, onChange, onReset }: Props) {
  const id = useId();
  const parsed = draft === undefined ? null : parseInput(field, draft);
  const rows = parsed?.ok ? classify(field, parsed.value, delayApplies) : [];
  const edited = draft !== undefined && (parsed?.ok === false || rows.length > 0);
  const unit = unitText(field.unit);
  const range = field.min !== null && field.max !== null ? `${field.min}..${field.max}` : field.min !== null ? `≥ ${field.min}` : field.max !== null ? `≤ ${field.max}` : null;
  return (
    <li className="settings-field" data-edited={edited ? "true" : undefined} data-path={field.path}>
      <label htmlFor={id} className="settings-label">
        <span className="font-bold text-bright">{fieldLabel(field.path, field.label)}</span>
        <span className="block text-muted [overflow-wrap:anywhere]">{field.path}</span>
      </label>
      <div className="settings-control">
        <span className="flex min-w-0 flex-wrap items-center gap-x-1">
          <Input field={field} draft={draft} disabled={disabled} onChange={onChange} id={id} describedBy={`${id}-meta`} />
          {unit ? <span className="text-muted">{unit}</span> : null}
          {edited ? (
            <button type="button" className="btn btn-sm" onClick={() => onReset(field.path)}>
              {f.reset}
            </button>
          ) : null}
        </span>
        {parsed && !parsed.ok ? <span className="block text-loss">{parseErrorText(parsed.error, field)}</span> : null}
        {rows.map((r) => {
          const [cls, word] = DIR_TAG[r.direction] ?? ["tag-info", r.direction];
          return (
            <span key={`${r.direction}`} className="block">
              <span className={`tag ${cls}`}>[{word}]</span> {valueText(field.value)} → <span className="text-bright">{r.added ? `+${r.added.join(", +")}` : r.removed ? `-${r.removed.join(", -")}` : valueText(r.new)}</span>
              {r.staged ? <span className="text-warn"> · 30 menit</span> : null}
            </span>
          );
        })}
      </div>
      <p id={`${id}-meta`} className="settings-meta m-0 text-muted">
        <span>{field.description}</span>
        <span>
          {" "}
          · {f.file}: <span className="text-fg">{valueText(field.value)}</span>
          {!field.in_file ? ` ${f.fromDefault}` : ""}
          {field.default !== null && field.default !== undefined ? ` · ${f.default}: ${valueText(field.default)}` : ""}
          {range ? ` · ${f.range} ${range}` : ""}
          {field.kind === "symbols" ? ` · ${f.symbolsHint}` : ""}
        </span>
        <span className="block">
          <span className={field.direction === "neutral" ? "" : "text-warn"}>{DIRECTION_TEXT[field.direction] ?? field.direction}</span> · {f.restart}
        </span>
      </p>
    </li>
  );
}
