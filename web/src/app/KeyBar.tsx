import { NavLink } from "react-router";
import { s } from "../i18n";
import { useCurrentProfile } from "./profile";
import { VIEWS, viewHref } from "./views";

interface KeyBarProps {
  onPalette: () => void;
  onHelp: () => void;
  onTheme: () => void;
  onProfile: () => void;
  onFilter: () => void;
  onKill: () => void;
}

function Hint({ k, label, onClick }: { k: string; label: string; onClick?: () => void }) {
  const body = (
    <>
      <span className="key">{k}</span>
      <span className="text-muted">{label}</span>
    </>
  );
  if (!onClick) return <span className="inline-flex items-center gap-1 whitespace-nowrap">{body}</span>;
  return (
    <button type="button" onClick={onClick} className="inline-flex cursor-pointer items-center gap-1 whitespace-nowrap border-0 bg-transparent p-0 font-[inherit] hover:[&>span:last-child]:text-fg">
      {body}
    </button>
  );
}

/** Bottom key-hint bar, htop style. Every hint is also a button for mouse users. */
export function KeyBar(props: KeyBarProps) {
  return (
    <footer className="keybar hidden md:block" aria-label="Pintasan tombol">
      <div className="flex flex-wrap items-center gap-x-2 px-1 leading-[1.7]">
        <Hint k="0-9" label={s.keys.views} />
        <Hint k="j/k" label={s.keys.rows} />
        <Hint k="Enter" label={s.keys.open} />
        <Hint k="/" label={s.keys.filter} onClick={props.onFilter} />
        <Hint k="p" label={s.keys.profile} onClick={props.onProfile} />
        <Hint k="t" label={s.keys.theme} onClick={props.onTheme} />
        <Hint k="?" label={s.keys.help} onClick={props.onHelp} />
        <Hint k="K" label={s.keys.kill} onClick={props.onKill} />
        <span className="ml-auto">
          <Hint k="^K" label={s.keys.palette} onClick={props.onPalette} />
        </span>
      </div>
    </footer>
  );
}

/** Phone: the key bar becomes a tab bar; nothing depends on a hardware keyboard. */
export function MobileTabs({ onMore }: { onMore: () => void }) {
  const { current } = useCurrentProfile();
  const tabs = VIEWS.filter((v) => v.tab);
  return (
    <nav aria-label={s.nav.main} className="keybar fixed inset-x-0 bottom-0 z-20 pb-[env(safe-area-inset-bottom)] md:hidden">
      <ul className="m-0 grid list-none grid-cols-5 p-0">
        {tabs.map((v) => (
          <li key={v.id} className="min-w-0">
            <NavLink
              to={viewHref(v, current)}
              end={v.path === "/"}
              className={({ isActive }) =>
                `focus-inset flex min-h-[3.4lh] flex-col items-center justify-center no-underline ${isActive ? "bg-bg-2 text-bright shadow-[inset_0_2px_0_var(--pri)]" : "text-muted"}`
              }
            >
              <span className="text-pri">{v.key}</span>
              <span className="max-w-full truncate px-[0.5ch]">{v.label}</span>
            </NavLink>
          </li>
        ))}
        <li className="min-w-0">
          <button
            type="button"
            onClick={onMore}
            className="focus-inset flex min-h-[3.4lh] w-full cursor-pointer flex-col items-center justify-center border-0 bg-transparent font-[inherit] text-muted"
          >
            <span className="text-pri" aria-hidden="true">
              &gt;_
            </span>
            <span>{s.nav.more}</span>
          </button>
        </li>
      </ul>
    </nav>
  );
}
