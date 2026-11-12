import type { ViewDef } from "../app/views";
import { s } from "../i18n";
import { Pane } from "../ui/Pane";

/** Clearly labelled placeholder for a stage after U1; lists what the stage brings, no fake data. */
export function SoonView({ view }: { view: ViewDef }) {
  const items = s.soon.items[view.id] ?? [];
  return (
    <div className="max-w-[80ch]">
      <h1 className="sr-only">{view.label}</h1>
      <Pane title={view.label} hotkey={view.key} aside={<span className="tag tag-skip">[{s.nav.soon.toUpperCase()}]</span>}>
        <p className="m-0 text-bright">{s.soon.body}</p>
        <p className="m-0 mt-[0.5lh] text-muted">{s.soon.plan}</p>
        <ul className="m-0 list-none p-0">
          {items.map((item) => (
            <li key={item}>
              <span className="text-muted" aria-hidden="true">
                ·{" "}
              </span>
              {item}
            </li>
          ))}
        </ul>
      </Pane>
    </div>
  );
}
