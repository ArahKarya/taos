import { NavLink } from "react-router";
import { s } from "../i18n";
import { usePrefs } from "./prefs";
import { useCurrentProfile } from "./profile";
import { VIEWS, viewHref, type ViewDef } from "./views";

function RailLink({ view, collapsed }: { view: ViewDef; collapsed: boolean }) {
  const { current } = useCurrentProfile();
  return (
    <NavLink
      to={viewHref(view, current)}
      end={view.path === "/"}
      aria-label={collapsed ? `${view.label}${view.soon ? ` (${s.nav.soon})` : ""}` : undefined}
      className={({ isActive }) =>
        `focus-inset flex items-center gap-1 px-1 no-underline ${isActive ? "bg-bg-2 text-bright shadow-[inset_2px_0_0_var(--pri)]" : view.soon ? "text-muted hover:text-fg" : "text-fg hover:text-bright"}`
      }
    >
      {({ isActive }) => (
        <>
          <span className={isActive ? "text-pri" : "text-muted"}>{view.key}</span>
          {collapsed ? null : (
            <>
              <span className="truncate">{view.label}</span>
              {view.soon ? <span className="ml-auto text-muted">{s.nav.soon}</span> : null}
            </>
          )}
        </>
      )}
    </NavLink>
  );
}

/** Left navigation rail (desktop/tablet). Collapses to the digit column. */
export function Rail() {
  const { prefs, update } = usePrefs();
  const collapsed = prefs.railCollapsed;
  const ready = VIEWS.filter((v) => !v.soon);
  const soon = VIEWS.filter((v) => v.soon);
  return (
    <nav
      aria-label={s.nav.main}
      className={`hidden shrink-0 flex-col border-r border-line md:flex ${collapsed ? "w-[5ch]" : "w-[30ch]"}`}
    >
      <ul className="m-0 list-none p-0 pt-[0.5lh]">
        {ready.map((v) => (
          <li key={v.id}>
            <RailLink view={v} collapsed={collapsed} />
          </li>
        ))}
      </ul>
      <div className="mx-1 my-[0.25lh] border-t border-dashed border-line" aria-hidden="true" />
      <ul className="m-0 list-none p-0">
        {soon.map((v) => (
          <li key={v.id}>
            <RailLink view={v} collapsed={collapsed} />
          </li>
        ))}
      </ul>
      <button
        type="button"
        className="focus-inset mt-auto cursor-pointer border-0 border-t border-line bg-transparent px-1 py-[0.25lh] text-left font-[inherit] text-muted hover:text-fg"
        onClick={() => update({ railCollapsed: !collapsed })}
        aria-label={collapsed ? s.nav.expand : s.nav.collapse}
        aria-expanded={!collapsed}
      >
        <span className="keycap">[</span> {collapsed ? "»" : `« ${s.keys.rail}`}
      </button>
    </nav>
  );
}
