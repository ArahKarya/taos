import { useQueryClient } from "@tanstack/react-query";
import { lazy, Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { Route, Routes, useLocation, useNavigate } from "react-router";
import { api } from "../api/endpoints";
import { useActions } from "../actions/ActionsProvider";
import { useSession } from "../api/queries";
import { s } from "../i18n";
import { Skeleton } from "../ui/States";
import { Banners } from "./Banners";
import type { Command } from "./commands";
import { Help } from "./Help";
import { KeyBar, MobileTabs } from "./KeyBar";
import { Palette } from "./Palette";
import { toggledScheme, usePrefs, type Scheme } from "./prefs";
import { ProfileContext } from "./profile";
import { Rail } from "./Rail";
import { StatusLine } from "./StatusLine";
import { fkeyTarget } from "./terminal";
import { useTerminalNav } from "./useTerminalNav";
import { useGlobalKeys } from "./useGlobalKeys";
import { profileFromPath, VIEWS, viewForPath, viewHref } from "./views";
import { OverviewView } from "../views/overview/OverviewView";
import { SoonView } from "../views/SoonView";

const TradingView = lazy(() => import("../views/trading/TradingView"));
const RiskView = lazy(() => import("../views/risk/RiskView"));
const SystemView = lazy(() => import("../views/system/SystemView"));
const LogView = lazy(() => import("../views/logs/LogView"));
const AuditView = lazy(() => import("../views/audit/AuditView"));
const StrategiesView = lazy(() => import("../views/strategies/StrategiesView"));
const ResearchView = lazy(() => import("../views/research/ResearchView"));
const AgentView = lazy(() => import("../views/agents/AgentView"));
const SettingsView = lazy(() => import("../views/settings/SettingsView"));
const PromotionView = lazy(() => import("../views/promotion/PromotionView"));
const MonitorView = lazy(() => import("../views/monitor/MonitorView"));
const ReviewView = lazy(() => import("../views/review/ReviewView"));
const RegimeView = lazy(() => import("../views/regime/RegimeView"));
const DataView = lazy(() => import("../views/data/DataView"));

interface ShellProps {
  onAddProfile: () => void;
  onLoggedOut: () => void;
}

function useProfileState(profiles: string[]) {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const { prefs, update } = usePrefs();
  const fromPath = profileFromPath(pathname);
  const remembered = prefs.lastProfile && profiles.includes(prefs.lastProfile) ? prefs.lastProfile : null;
  const current = fromPath ?? remembered ?? profiles[0] ?? null;

  useEffect(() => {
    if (current && current !== prefs.lastProfile) update({ lastProfile: current });
  }, [current, prefs.lastProfile, update]);

  const select = useCallback(
    (profile: string) => {
      update({ lastProfile: profile });
      const view = viewForPath(pathname);
      if (view.perProfile) navigate(viewHref(view, profile));
    },
    [navigate, pathname, update],
  );
  return { current, select };
}

const SCHEMES: Scheme[] = ["amber", "green", "paper", "system"];

export function Shell({ onAddProfile, onLoggedOut }: ShellProps) {
  const session = useSession().data?.data;
  const profiles = useMemo(() => session?.profiles ?? [], [session]);
  const pollS = session?.poll_interval_s ?? 15;
  const tokenAuth = session?.auth === "token";
  const { current, select } = useProfileState(profiles);
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const { prefs, update } = usePrefs();
  const queryClient = useQueryClient();
  const [palette, setPalette] = useState<{ open: boolean; query: string }>({ open: false, query: "" });
  const [help, setHelp] = useState(false);
  const actions = useActions();
  const terminalGo = useTerminalNav(current);
  const onFKey = useCallback(
    (key: string) => {
      const target = fkeyTarget(key);
      if (target) terminalGo(target);
    },
    [terminalGo],
  );

  const openPalette = useCallback((query = "") => setPalette({ open: true, query }), []);
  const goView = useCallback(
    (key: string) => {
      const v = VIEWS.find((x) => x.key === key || x.letter === key);
      if (v) navigate(viewHref(v, current));
    },
    [current, navigate],
  );
  const toggleTheme = useCallback(() => update({ scheme: toggledScheme(prefs.scheme) }), [prefs.scheme, update]);
  const focusFilter = useCallback(() => {
    document.querySelector<HTMLElement>("main [data-filter]")?.focus();
  }, []);

  const logout = useCallback(async () => {
    try {
      await api.logout();
    } finally {
      queryClient.clear();
      onLoggedOut();
    }
  }, [onLoggedOut, queryClient]);

  const commands = useMemo<Command[]>(
    () => [
      ...VIEWS.map((v) => ({
        id: `view-${v.id}`,
        group: s.palette.go,
        label: v.soon ? `${v.label} (${s.nav.soon})` : v.label,
        hint: v.key,
        run: () => navigate(viewHref(v, current)),
      })),
      ...profiles.map((p) => ({ id: `profile-${p}`, group: s.palette.profile, label: p, hint: p === current ? "●" : "", run: () => select(p) })),
      { id: "theme-toggle", group: s.palette.theme, label: s.palette.toggleTheme, hint: "t", run: toggleTheme },
      ...SCHEMES.map((sc) => ({
        id: `scheme-${sc}`,
        group: s.palette.theme,
        label: s.theme[sc],
        hint: prefs.scheme === sc ? "●" : "",
        run: () => update({ scheme: sc }),
      })),
      { id: "scanlines", group: s.palette.theme, label: `${s.palette.scanlines}: ${prefs.scanlines ? "on" : "off"}`, run: () => update({ scanlines: !prefs.scanlines }) },
      { id: "rail", group: s.palette.go, label: s.palette.rail, hint: "[", run: () => update({ railCollapsed: !prefs.railCollapsed }) },
      ...(current ? [{ id: "promotion", group: s.palette.go, label: `${s.nav.system} › Promosi mode`, run: () => navigate(`/sistem/${encodeURIComponent(current)}/promosi`) }] : []),
      ...(current ? [{ id: "kill", group: s.palette.act, label: `${s.palette.kill} · ${current}`, hint: "K", run: () => actions.kill(current) }] : []),
      { id: "help", group: s.palette.go, label: s.palette.help, hint: "?", run: () => setHelp(true) },
      // Tailnet mode has no login, so nothing to add or log out of.
      ...(tokenAuth
        ? [
            { id: "add-profile", group: s.palette.profile, label: s.palette.addProfile, run: onAddProfile },
            { id: "logout", group: s.palette.profile, label: s.palette.logout, run: () => void logout() },
          ]
        : []),
    ],
    [actions, current, logout, navigate, onAddProfile, prefs, profiles, select, toggleTheme, update, tokenAuth],
  );

  useGlobalKeys({
    view: goView,
    goto: goView,
    palette: () => openPalette(),
    profile: () => openPalette(`${s.palette.profile} `),
    help: () => setHelp(true),
    theme: toggleTheme,
    filter: focusFilter,
    rail: () => update({ railCollapsed: !prefs.railCollapsed }),
    kill: () => {
      if (current) actions.kill(current);
    },
    fkey: onFKey,
  });

  const ctx = useMemo(() => ({ current, all: profiles, pollS, select }), [current, profiles, pollS, select]);

  return (
    <ProfileContext.Provider value={ctx}>
      <a href="#main" className="skip-link">
        {s.app.skip}
      </a>
      <div className="flex min-h-dvh flex-col">
        <div className="sticky top-0 z-10">
          <StatusLine />
          <Banners />
        </div>
        <div className="flex min-h-0 flex-1">
          <Rail />
          <main id="main" tabIndex={-1} className="min-w-0 flex-1 px-1 pb-[5lh] pt-[0.25lh] outline-none md:px-2 md:pb-[1lh]">
            <div key={pathname} className="view-enter">
              <Suspense fallback={<Skeleton lines={6} />}>
                <Routes>
                  <Route path="/" element={<OverviewView />} />
                  <Route path="/trading/:profile?" element={<TradingView />} />
                  <Route path="/risiko/:profile?" element={<RiskView />} />
                  <Route path="/sistem/:profile?" element={<SystemView />} />
                  <Route path="/sistem/:profile/promosi" element={<PromotionView />} />
                  <Route path="/pengaturan/:profile?" element={<SettingsView />} />
                  <Route path="/log/:profile?" element={<LogView />} />
                  <Route path="/audit/:profile?" element={<AuditView />} />
                  <Route path="/strategi/:profile?/:name?/:tab?" element={<StrategiesView />} />
                  <Route path="/riset/:profile?" element={<ResearchView />} />
                  <Route path="/agent/:profile?" element={<AgentView />} />
                  <Route path="/monitor/:profile?" element={<MonitorView />} />
                  <Route path="/tinjau/:profile?" element={<ReviewView />} />
                  <Route path="/regime/:profile?" element={<RegimeView />} />
                  <Route path="/data/:profile?" element={<DataView />} />
                  {VIEWS.filter((v) => v.soon).map((v) => (
                    <Route key={v.id} path={v.path} element={<SoonView view={v} />} />
                  ))}
                  <Route path="*" element={<OverviewView />} />
                </Routes>
              </Suspense>
            </div>
          </main>
        </div>
        <KeyBar
          onPalette={() => openPalette()}
          onHelp={() => setHelp(true)}
          onTheme={toggleTheme}
          onProfile={() => openPalette(`${s.palette.profile} `)}
          onFilter={focusFilter}
          onKill={() => {
            if (current) actions.kill(current);
          }}
          onFKey={onFKey}
        />
        <MobileTabs onMore={() => openPalette()} />
      </div>
      <Palette open={palette.open} initialQuery={palette.query} commands={commands} onClose={() => setPalette({ open: false, query: "" })} />
      <Help open={help} onClose={() => setHelp(false)} />
    </ProfileContext.Provider>
  );
}
