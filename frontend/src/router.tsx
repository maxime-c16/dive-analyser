import { primaryTabFor, type PrimaryTab } from './navigation/mobileNavigation'
import { MobileShellContext } from './navigation/mobileShellActions'
import { useMobileNavPolicy, useTabMemory } from './navigation/useMobileNavigation'
import './navigation/mobileNavigation.css'
import { useModalOverlay } from './utils/overlays'
import PageLoading from './components/PageLoading'
import React, { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  Routes,
  Route,
  NavLink,
  Link,
  useLocation,
  useMatch,
  useNavigate,
  Navigate,
} from "react-router-dom";
import { useTranslation } from "react-i18next";
// Side-effect i18next init: tests render Router standalone (no App shell),
// so the default instance must exist before any useTranslation consumer.
import "./i18n";
import Login from "./pages/Login";
import Register from "./pages/Register";
import Dives from "./pages/Dives";
import { useNavigationIntent } from "./hooks/useNavigationIntent";
import { loadChunk, loadChunkPrefetch } from "./utils/chunkLoad";
import RouteErrorBoundary from "./components/RouteErrorBoundary";

import { useAuth } from "./contexts/AuthContext";
import MemberAvatar from './components/MemberAvatar'
import { WhatsNewProvider, WhatsNewButton } from "./components/WhatsNew";
import { NotificationsProvider, NotificationsButton } from "./components/Notifications";
import PushWelcomePrompt from "./components/PushWelcomePrompt";
import { journeyOpen } from "./components/GettingStarted";
import { MessagesUnreadProvider, MessagesUnreadBadge, useMessagesUnreadAria } from "./components/MessagesUnread";
import {
  BarChart3,
  Send,
  BookOpen,
  Calculator,
  CalendarDays,
  ChevronDown,
  ChevronRight,
  ClipboardCheck,
  Film,
  Gauge,
  HardDriveDownload,
  ShieldCheck,
  UserRound,
  Users,
  Waves,
  X,
} from "lucide-react";
const SeriesPage = lazy(() => loadChunk(() => import("./pages/Series")));
const loadCalendar = () => import("./pages/Calendar");
const CalendarPage = lazy(() => loadChunk(loadCalendar));
const loadSharedDive = () => loadChunk(() => import("./pages/SharedDive"));
const SharedDive = lazy(loadSharedDive);
const loadSharedSession = () => loadChunk(() => import("./pages/SharedSession"));
const SharedSession = lazy(loadSharedSession);
const loadSessionVideos = () => import("./pages/SessionVideos");
const SessionVideoPage = lazy(() => loadChunk(loadSessionVideos));
const loadClipTriage = () => import("./pages/ClipTriage");
const ClipTriage = lazy(() => loadChunk(loadClipTriage));
const loadClaim = () => loadChunk(() => import("./pages/Claim"));
const EmailReaction = lazy(() => loadChunk(() => import("./pages/EmailReaction")));
const Compare = lazy(() => loadChunk(() => import("./pages/Compare")));
const Claim = lazy(loadClaim);
const loadInvite = () => loadChunk(() => import("./pages/Invite"));
const Invite = lazy(loadInvite);
const loadDeposits = () => loadChunk(() => import("./pages/Deposits"));
const Deposits = lazy(loadDeposits);
const loadDashboard = () => import("./pages/Dashboard");
const Dashboard = lazy(() => loadChunk(loadDashboard));
const loadAnalytics = () => import("./pages/Analytics");
const Analytics = lazy(() => loadChunk(loadAnalytics));
const loadSessions = () => import("./pages/Sessions");
const Sessions = lazy(() => loadChunk(loadSessions));
const loadJourney = () => import("./pages/Journey");
const Journey = lazy(() => loadChunk(loadJourney));
const loadDiveAnalysis = () => loadChunk(() => import("./pages/DiveAnalysis"));
const DiveAnalysis = lazy(loadDiveAnalysis);
const loadCodeAnalysis = () => loadChunk(() => import("./pages/CodeAnalysis"));
const CodeAnalysis = lazy(loadCodeAnalysis);
const loadRepresentativeMedia = () => import("./pages/RepresentativeMedia");
const RepresentativeMedia = lazy(() => loadChunk(loadRepresentativeMedia));
const loadMediaRecall = () => import("./pages/MediaRecall");
const MediaRecall = lazy(() => loadChunk(loadMediaRecall));
const loadP5Canary = () => loadChunk(() => import("./pages/P5Canary"));
const P5Canary = lazy(loadP5Canary);
const loadAdmin = () => import("./pages/Admin");
const Admin = lazy(() => loadChunk(loadAdmin));
const AdminAccount = lazy(() => loadChunk(() => import("./pages/AdminAccount")));
const loadAccount = () => import("./pages/Account");
const Account = lazy(() => loadChunk(loadAccount));
const loadMessages = () => import("./pages/Messages");
const Messages = lazy(() => loadChunk(loadMessages));
const loadCommunity = () => import("./pages/Community");
const Community = lazy(() => loadChunk(loadCommunity));
const loadMemberProfile = () => import("./pages/MemberProfile");
const MemberProfile = lazy(() => loadChunk(loadMemberProfile));
const loadEvaluations = () => import("./pages/Evaluations");
const Evaluations = lazy(() => loadChunk(loadEvaluations));
// Design-review mock (fixture data, no backend): dev-only, never shipped.
const loadEvaluationDemo = (): Promise<{ default: React.ComponentType }> =>
  (import.meta.env.DEV
    ? loadChunk(() => import("./pages/EvaluationDemo"))
    : Promise.resolve({ default: () => null })) as unknown as Promise<{ default: React.ComponentType }>;
const EvaluationDemo = lazy(loadEvaluationDemo);
const loadForYou = () => import("./pages/ForYou");
const ForYou = lazy(() => loadChunk(loadForYou));
const loadDDLookup = () => import("./pages/DDLookup");
const DDLookup = lazy(() => loadChunk(loadDDLookup));
const loadNotifications = () => import("./pages/Notifications");
const Notifications = lazy(() => loadChunk(loadNotifications));

const routeLoaders: Record<string, () => Promise<unknown>> = {
  '/dashboard': loadDashboard, '/analytics': loadAnalytics,
  '/sessions': loadSessions, '/journey': loadJourney,
  '/media/representatives': loadRepresentativeMedia, '/media/recall': loadMediaRecall,
  '/admin': loadAdmin, '/account': loadAccount, '/users': loadMemberProfile, '/notifications': loadNotifications,
  '/messages': loadMessages, '/evaluations': loadEvaluations, '/community': loadCommunity,
  '/calendar': loadCalendar, '/triage': loadClipTriage, '/dives/for-you': loadForYou, '/dd': loadDDLookup,
};

function IntentNavLink({ primaryActive, end, caseSensitive, ...props }: React.ComponentProps<typeof NavLink> & { primaryActive?: boolean }) {
  const targetPath = typeof props.to === 'string' ? props.to : props.to.pathname ?? '';
  const path = targetPath.split(/[?#]/)[0];
  // Prefetch, not the route loader: a failed speculative import must never
  // auto-reload the page the user is looking at (lead reads, wip fields…).
  const loader = routeLoaders[path];
  const prefetch = loader ? () => loadChunkPrefetch(loader) : undefined;
  const intent = useNavigationIntent(path, prefetch);
  if (primaryActive !== undefined) return <Link {...intent} {...props} className={typeof props.className === 'string' ? props.className : undefined} style={typeof props.style === 'object' ? props.style : undefined} aria-current={primaryActive ? 'page' : undefined}>{typeof props.children === 'function' ? null : props.children}</Link>;
  return <NavLink {...intent} {...props} end={end} caseSensitive={caseSensitive} />;
}

/**
 * Navigation labels are translation KEYS, not strings: components stay static
 * so a language change re-renders labels through useTranslation lookups.
 */
const basePrimaryNav = [
  { to: "/dives", label: "nav.dives", icon: Waves } as NavItem,
  { to: "/messages", label: "nav.messages", icon: Send } as NavItem,
  { to: "/community", label: "nav.community", icon: Users } as NavItem,
  { to: "/evaluations", label: "nav.evaluations", icon: ClipboardCheck } as NavItem,
];
const calendarNavItem = { to: '/calendar', label: 'nav.calendar', icon: CalendarDays } as NavItem;

/** Calendar is a server-flagged destination (CALENDAR_ENABLED, default off):
 * off keeps the existing four labelled mobile targets; on gives five
 * equal icon-only targets with accessible names. */
function useCalendarEnabled(): boolean {
  const { user } = useAuth();
  return user?.features?.calendar === true;
}

function usePrimaryNav(): NavItem[] {
  const calendar = useCalendarEnabled();
  return calendar ? [...basePrimaryNav.slice(0, 3), calendarNavItem, basePrimaryNav[3]] : basePrimaryNav;
}

const secondaryNav = [
  { to: "/dashboard", label: "nav.overview", icon: Gauge },
  { to: "/journey", label: "nav.journey", icon: BookOpen },
  { to: "/analytics", label: "nav.analytics", icon: BarChart3 },
  { to: "/media/representatives", label: "nav.representatives", icon: Film },
  { to: "/sessions", label: "nav.sessions", icon: CalendarDays },
];

const operationsNav = [
  { to: "/triage", label: "nav.clipTriage", icon: Film },
  { to: "/media/recall", label: "nav.mediaRecall", icon: HardDriveDownload },
  { to: "/admin", label: "nav.administration", icon: ShieldCheck },
];

type NavItem = {
  to: string;
  label: string;
  icon: React.ComponentType<{ className?: string }>;
};

function AppNavLink({
  to,
  label,
  icon: Icon,
  emphasis = false,
}: NavItem & { emphasis?: boolean }) {
  const { t } = useTranslation();
  const messagesAria = useMessagesUnreadAria();
  const location = useLocation();
  const primary = emphasis ? primaryTabFor(to) : null;
  const selected = primary ? primaryTabFor(location.pathname) === primary : undefined;
  const navClasses = (isActive: boolean) => [
    "flex items-center gap-3 rounded-lg px-3 py-2.5 transition-colors",
    emphasis ? "text-[15px] font-medium" : "text-sm font-medium",
    isActive
      ? "bg-app-panel-elevated text-app-text font-semibold"
      : "text-app-muted hover:bg-[var(--app-hover)] hover:text-app-text",
  ].join(" ");
  return (
    <IntentNavLink
      to={to}
      end={to === "/"}
      aria-label={to === "/messages" ? messagesAria : undefined}
      primaryActive={selected}
      className={selected === undefined ? ({ isActive }) => navClasses(isActive) : navClasses(selected)}
    >
      <Icon className={emphasis ? "h-[18px] w-[18px] shrink-0" : "h-4 w-4 shrink-0"} />
      <span>{t(label)}</span>
      {to === "/messages" && <MessagesUnreadBadge className="ml-auto" />}
    </IntentNavLink>
  );
}

function NavigationDisclosure({ compact = false, review = false }: { compact?: boolean; review?: boolean }) {
  const [open, setOpen] = useState(false);
  const { t } = useTranslation();
  const id = `${review ? "review" : "operations"}-navigation${compact ? "-mobile" : "-desktop"}`;
  return (
    <div>
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
        aria-controls={id}
        className={
          compact
            ? "touch-target flex w-full items-center justify-between border border-app bg-app-panel-elevated px-4 text-base font-medium text-app-muted"
            : "flex w-full items-center justify-between px-3 py-2 text-[11px] font-semibold uppercase tracking-[0.14em] text-app-muted hover:text-app-text"
        }
      >
        {t(review ? "nav.review" : "nav.operations")}
        <ChevronDown
          className={`h-4 w-4 transition-transform ${open ? "rotate-180" : ""}`}
        />
      </button>
      {open && (
        <nav
          id={id}
          aria-label={t(review ? "nav.secondaryNavigationAria" : "nav.operationsAria")}
          className={compact ? "mt-2 grid gap-2" : "mt-2 space-y-1"}
        >
          {(review ? secondaryNav : operationsNav).map((item) => (
            <AppNavLink key={item.to} {...item} emphasis={compact} />
          ))}
        </nav>
      )}
    </div>
  );
}

type Crumb = { label?: string; href?: string; labelKey?: string };

/**
 * User-visible breadcrumb trail for a pathname. Hidden operational routes
 * and deep viewer/analysis paths never expose router-internal hierarchy:
 * only destinations a user can actually navigate to become links.
 */
export function breadcrumbTrail(
  pathname: string,
  translate: (key: string) => string = (key) => key,
): Crumb[] {
  if (/^\/calendar(?:\/|$)/.test(pathname)) {
    return pathname === "/calendar"
      ? [{ labelKey: "nav.calendar" }]
      : [{ labelKey: "nav.calendar", href: "/calendar" }, { labelKey: "breadcrumbs.session" }];
  }
  if (pathname === "/messages" || /^\/messages\/\d+\/?$/.test(pathname)) return [{ labelKey: "nav.messages" }];
  if (/^\/series(?:\/|$)/.test(pathname)) return [{ labelKey: "series.mySeries", href: pathname === "/series" ? undefined : "/series" }];
  const analysisMatch = pathname.match(/^\/dives\/analysis\/([^/]+)(?:\/details)?\/?$/);
  if (analysisMatch) {
    return [
      { labelKey: "nav.dives", href: "/dives" },
      { label: `${decodeURIComponent(analysisMatch[1])} ${translate("breadcrumbs.analysis")}` },
    ];
  }
  if (/^\/community(?:\/|$)/.test(pathname)) return [{ labelKey: "nav.community" }];
  if (/^\/evaluations(?:\/|$)/.test(pathname)) return [{ labelKey: "nav.evaluations" }];
  switch (pathname) {
    case "/":
    case "/dives":
      return [{ labelKey: "nav.dives" }];
    case "/dashboard":
      return [{ labelKey: "nav.overview" }];
    case "/journey":
      return [{ labelKey: "nav.journey" }];
    case "/analytics":
      return [{ labelKey: "nav.analytics" }];
    case "/sessions":
      return [{ labelKey: "nav.sessions" }];
    case "/triage":
      return [{ labelKey: "nav.clipTriage" }];
    case "/notifications":
      return [{ labelKey: "nav.notifications" }];
    case "/media/representatives":
      return [{ labelKey: "nav.representatives" }];
    case "/media/recall":
      return [{ labelKey: "nav.mediaRecall" }];
    case "/media/p5-canary":
      return [{ labelKey: "nav.playerCanary" }];
    case "/admin":
      return [{ labelKey: "nav.administration" }];
    case "/account":
      return [{ labelKey: "nav.account" }];
    default: {
      if (/^\/admin\/users\/\d+\/?$/.test(pathname)) return [{ labelKey: "nav.administration" }];  // the page has its own "All users" back row
      const usersMatch = pathname.match(/^\/users\/(\d+)\/?$/);
      if (usersMatch) return [{ labelKey: "nav.community", href: "/community" }, { labelKey: "profile.breadcrumb" }];
      const last = pathname.split("/").filter(Boolean).pop();
      return [{ label: last ? last.replace(/-/g, " ") : translate("nav.dives") }];
    }
  }
}

function Breadcrumbs() {
  const location = useLocation();
  const { t } = useTranslation();
  const crumbs = breadcrumbTrail(location.pathname, t);
  // Top-level destinations already announce themselves in the sidebar and page H1.
  // Only nested pages (2+ levels deep) need a quiet trail back to their parent.
  if (crumbs.length <= 1) return null;

  return (
    <nav
      aria-label={t("nav.breadcrumbAria")}
      className="mb-3 hidden w-full max-w-[1440px] items-center gap-1.5 overflow-x-auto text-xs font-medium text-app-muted sm:flex"
    >
      {crumbs.map((crumb, index) => {
        const label = crumb.labelKey ? t(crumb.labelKey) : crumb.label;
        const isLast = index === crumbs.length - 1;
        return (
          <React.Fragment key={`${crumb.labelKey ?? crumb.label}-${index}`}>
            {index > 0 && <ChevronRight className="h-3.5 w-3.5 shrink-0 opacity-60" aria-hidden />}
            {crumb.href ? (
              <Link to={crumb.href} className="text-app-muted transition-colors hover:text-app-text">
                {label}
              </Link>
            ) : (
              <span aria-current={isLast ? "page" : undefined} className="text-app-text">{label}</span>
            )}
          </React.Fragment>
        );
      })}
    </nav>
  );
}

/** Mobile shell top: pages put the actions in their title row through
 * MobileShellActions; pages that don't get them in a fallback bar. */
function MobileShell({ children }: { children: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  const [claims, setClaims] = useState(0);
  const claim = useCallback(() => { setClaims(count => count + 1); return () => setClaims(count => count - 1); }, []);
  const location = useLocation();
  const { user } = useAuth();
  const { t } = useTranslation();
  const friend = !user?.is_admin;

  useEffect(() => {
    setOpen(false);
  }, [location.pathname]);
  const menuRef = useRef<HTMLDivElement>(null);
  const menuTriggerRef = useRef<HTMLButtonElement>(null);
  useModalOverlay(menuRef, { enabled: open, onClose: () => setOpen(false), returnFocus: () => menuTriggerRef.current });
  useEffect(() => {
    const media = window.matchMedia?.('(min-width: 1024px)');
    if (!media) return;
    const closeOnDesktop = () => { if (media.matches) setOpen(false); };
    closeOnDesktop();
    media.addEventListener('change', closeOnDesktop);
    return () => media.removeEventListener('change', closeOnDesktop);
  }, []);

  const shell = useMemo(() => ({
    claim,
    actions: <>
      <NotificationsButton compact />
      <button type="button" aria-expanded={open} ref={menuTriggerRef} aria-controls="mobile-navigation"
        onClick={() => setOpen(true)} className="mobile-account-trigger touch-target inline-flex items-center justify-center rounded-full border border-app bg-app-panel text-app-text"
        aria-label={t("nav.accountNavigationAria")}>
        {user ? <MemberAvatar member={user} size={32} /> : <UserRound className="h-5 w-5" />}
      </button>
    </>,
  }), [claim, open, t, user]);

  return (
    <MobileShellContext.Provider value={shell}>
      {claims === 0 && <header className="mobile-header lg:hidden">
        <div className="mobile-shell-actions flex min-h-14 items-center justify-end gap-2 px-4">{shell.actions}</div>
      </header>}
      {open && <div className="fixed inset-0 z-50 bg-black/50" onClick={() => setOpen(false)}>
        <div id="mobile-navigation" ref={menuRef} tabIndex={-1} role="dialog" aria-modal="true" aria-label={t("nav.accountNavigationAria")}
          className="mobile-account-sheet border border-app bg-app p-4 text-app-text" onClick={event => event.stopPropagation()}>
          <div className="mb-4 flex items-center justify-between gap-3"><span className="truncate font-semibold">{user?.display_name}</span>
            <button type="button" className="touch-target inline-flex items-center justify-center" onClick={() => setOpen(false)} aria-label={t("nav.closeNavigation")}><X className="h-5 w-5" /></button>
          </div>
          <nav aria-label={t("nav.accountNavigationAria")} className="grid gap-2">
            <IntentNavLink to="/account" onClick={() => setOpen(false)} className="touch-target flex items-center gap-3 border border-app bg-app-panel-elevated px-4"><UserRound className="h-5 w-5" />{t("nav.account")}</IntentNavLink>
            {user && <IntentNavLink to={`/users/${user.user_id}`} onClick={() => setOpen(false)} className="touch-target flex items-center gap-3 border border-app bg-app-panel-elevated px-4"><Users className="h-5 w-5" />{t("nav.myProfile")}</IntentNavLink>}
            <IntentNavLink to="/dd" onClick={() => setOpen(false)} className="touch-target flex items-center gap-3 border border-app bg-app-panel-elevated px-4"><Calculator className="h-5 w-5" />{t("nav.ddTable")}</IntentNavLink>
            <WhatsNewButton />
          </nav>
          {!friend && <div className="mt-5"><NavigationDisclosure compact review /></div>}
          {!friend && <div className="mt-5"><NavigationDisclosure compact /></div>}
        </div>
      </div>}
      {children}
    </MobileShellContext.Provider>
  );
}

function MobileTabLink({ item, active, location, remembered, iconOnly }: {
  item: NavItem;
  active: PrimaryTab | null;
  location: ReturnType<typeof useLocation>;
  remembered: ReturnType<typeof useTabMemory>;
  iconOnly: boolean;
}) {
  const { t } = useTranslation();
  const messagesAria = useMessagesUnreadAria();
  const { to, label, icon: Icon } = item;
  const tab = primaryTabFor(to), memory = remembered(tab);
  const rootActive = active === tab && location.pathname.replace(/\/$/, '') === to;
  const destination = active === tab ? (rootActive ? location.pathname + location.search : to) : memory?.url ?? to;
  return <IntentNavLink primaryActive={active === tab} to={destination} aria-current={active === tab ? 'page' : undefined}
    aria-label={tab === 'messages' ? messagesAria : t(label)}
    state={{ mobileTabRestore: active === tab ? 0 : memory?.scroll ?? 0 }}
    className={`mobile-tab ${active === tab ? 'mobile-tab-active' : ''}`}
    onClick={event => {
      if (rootActive && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey && event.button === 0) {
        event.preventDefault(); window.scrollTo({ top: 0, behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' });
      }
    }}><span className="relative"><Icon className="h-5 w-5" />
      {tab === 'messages' && <MessagesUnreadBadge className="absolute -top-1.5 -right-2.5" />}</span><span className={iconOnly ? "sr-only" : undefined}><span className="mobile-label-full">{t(label)}</span><span className="mobile-label-compact" aria-hidden="true">{t(`nav.compact.${tab}`)}</span></span></IntentNavLink>;
}

function MobileTabBar({ policy, remembered }: { policy: ReturnType<typeof useMobileNavPolicy>; remembered: ReturnType<typeof useTabMemory> }) {
  const { t } = useTranslation();
  const location = useLocation();
  const bar = useRef<HTMLElement>(null);
  const active = primaryTabFor(location.pathname);
  const items = usePrimaryNav();
  const five = items.length === 5;
  useLayoutEffect(() => {
    const root = document.documentElement;
    if (policy !== 'visible' || !bar.current) { root.style.setProperty('--mobile-nav-offset', '0px'); return; }
    const update = () => {
      if (!bar.current) return;
      const rect = bar.current.getBoundingClientRect();
      root.style.setProperty('--mobile-nav-offset', `${window.innerHeight - rect.top + 8}px`);
    };
    update();
    const observer = new ResizeObserver(update); observer.observe(bar.current);
    window.addEventListener('resize', update);
    return () => { observer.disconnect(); window.removeEventListener('resize', update); root.style.setProperty('--mobile-nav-offset', '0px'); };
  }, [policy]);
  if (policy !== 'visible') return null;
  return <nav ref={bar} className={`mobile-tab-bar lg:hidden ${five ? "calendar-five-tabs" : ""}`} aria-label={t('nav.primaryNavigationAria')}>
    {items.map(item => <MobileTabLink key={item.to} item={item} active={active} location={location} remembered={remembered} iconOnly={false} />)}
  </nav>;
}

/**
 * Skip links must not leave a `#main-content` fragment behind. A fragment
 * navigation focuses the target, but the fragment then survives in the
 * session history: search-param navigations keep it and every back
 * traversal to such an URL re-runs the fragment navigation, refocusing
 * <main> over whatever focus the app restored (e.g. the Library card that
 * had opened the clip viewer). Focusing the landmark manually keeps the
 * keyboard behavior and leaves the history fragment-free. The URL is
 * replaced through React Router (same entry, location.state preserved,
 * no extra history insert): useLocation then matches the address bar, so
 * useTabMemory can never persist a stale fragment that would replay the
 * focus jump when a restored mobile tab lands.
 */
function useSkipToMainContent() {
  const navigate = useNavigate();
  const location = useLocation();
  return (event: React.MouseEvent<HTMLAnchorElement>) => {
    if (event.defaultPrevented || event.button !== 0 || event.shiftKey || event.ctrlKey || event.altKey || event.metaKey) return;
    event.preventDefault();
    const main = document.getElementById("main-content");
    main?.focus({ preventScroll: true });
    main?.scrollIntoView?.();
    // A fragment may already be in the URL (reloaded skip, pasted link):
    // replace this history entry (never insert) without it.
    if (location.hash) {
      navigate({ pathname: location.pathname, search: location.search }, {
        replace: true,
        state: location.state,
        preventScrollReset: true,
      });
    }
  };
}

function Layout({ children }: { children: React.ReactNode }) {
  const { user } = useAuth();
  const accountRoute = useMatch("/account");
  const { t } = useTranslation();
  const friend = !user?.is_admin;
  const policy = useMobileNavPolicy();
  const remembered = useTabMemory(user?.user_id);
  const primaryNavItems = usePrimaryNav();
  const skipToMainContent = useSkipToMainContent();
  return (
    <div className="min-h-screen min-w-0 bg-app text-app-text">
      {user && !accountRoute && !journeyOpen(user) && <PushWelcomePrompt key={user.user_id} accountId={user.user_id} />}
      <a href="#main-content" className="skip-link" onClick={skipToMainContent}>
        {t("nav.skipToContent")}
      </a>
      <div className="flex min-h-screen w-full">
        <aside className="hidden w-60 shrink-0 border-r border-app bg-app-panel/40 lg:block" aria-label={t("nav.workspaceSidebarAria")}>
          <div className="workspace-top sticky top-0 flex h-dvh flex-col overflow-y-auto px-4 pb-5">
            <div className="workspace-heading flex shrink-0 items-center border-b border-app">
              <IntentNavLink
                to="/dives"
                className="flex min-h-11 w-full items-center gap-2.5 rounded-lg px-2 text-left text-app-text transition-colors hover:bg-white/[0.04] hover:text-app-text focus-visible:outline focus-visible:outline-2 focus-visible:outline-app-accent"
              >
                <img src="/icons/icon.svg" alt="" width={26} height={26} />
                <span className="text-[16px] font-semibold tracking-tight text-app-text">Dive Analyser</span>
              </IntentNavLink>
            </div>

            <nav className="mt-4 space-y-0.5" aria-label={t("nav.primaryNavigationAria")}>
              {primaryNavItems.map((item) => (
                <AppNavLink key={item.to} {...item} emphasis />
              ))}
            </nav>

            {!friend && (
              <div className="mt-5 space-y-1 border-t border-app pt-3">
                <NavigationDisclosure review />
                <NavigationDisclosure />
              </div>
            )}

            <div className="mt-auto shrink-0 pt-4">
              <div className="space-y-0.5 border-t border-app pt-3">
                <IntentNavLink to="/dd" className="flex min-h-11 w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-sm text-app-text hover:bg-[var(--app-hover)]">
                  <Calculator className="h-4 w-4" />{t("nav.ddTable")}
                </IntentNavLink>
                <WhatsNewButton />
                <NotificationsButton />
              </div>
              <div className="mt-2 border-t border-app pt-2">
                <IntentNavLink
                  to="/account"
                  aria-label={t("nav.account")}
                  className={({ isActive }) =>
                    `flex min-h-11 w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-sm transition-colors ${
                      isActive
                        ? "bg-app-panel-elevated text-app-text"
                        : "text-app-text hover:bg-[var(--app-hover)]"
                    }`
                  }
                >
                  {user && <MemberAvatar member={user} size={28} />}
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium text-app-text">{user?.display_name ?? user?.email}</span>
                    <span className="block text-xs text-app-muted">{t("nav.account")}</span>
                  </span>
                  <ChevronRight className="h-4 w-4 shrink-0 text-app-muted" />
                </IntentNavLink>
              </div>
            </div>

          </div>
        </aside>

        <div className="flex min-w-0 flex-1 flex-col">
          <MobileShell>
            <main id="main-content" tabIndex={-1} className="shell-main min-w-0 flex-1">
              <div className="workspace-top mx-auto w-full max-w-[1440px] px-4 py-5 sm:px-6 lg:px-8 lg:pb-8">
                <Breadcrumbs />
                {children}
              </div>
            </main>
          </MobileShell>
          <MobileTabBar policy={policy} remembered={remembered} />
        </div>
      </div>
    </div>
  );
}

/** `/` is the product entry: the Library. Query parameters are preserved. */
function RootRedirect() {
  const location = useLocation();
  return <Navigate to={`/dives${location.search}`} replace />;
}

/**
 * `/competitions` never owned unique content (it rendered Journey
 * directly). Compatibility redirect: old bookmarks land on Journey with
 * their query string intact; no separate page/component ownership.
 */
export function CompetitionsRedirect() {
  const location = useLocation();
  return <Navigate to={`/journey${location.search}`} replace />;
}

function NotFound() {
  const { t } = useTranslation();
  return (
    <div className="app-panel mx-auto mt-10 max-w-lg py-10 text-center">
      {/* The dive that never landed: silhouette cut from a recent smack. */}
      <img
        src="/not-found/dive-loop.gif"
        alt=""
        data-testid="nf-dive-loop"
        aria-hidden="true"
        draggable={false}
        className="mx-auto mb-3 w-44 motion-reduce:hidden"
      />
      <h1 className="text-2xl font-semibold text-app-text">{t("notFound.title")}</h1>
      <p className="mt-2 text-sm leading-6 text-app-muted">
        {t("notFound.body")}
      </p>
      <Link
        to="/dives"
        className="touch-target mt-6 inline-flex items-center gap-2 border border-app-accent bg-app-panel px-4 text-sm text-app-accent"
      >
        <Waves className="h-4 w-4" />
        {t("notFound.backToLibrary")}
      </Link>
    </div>
  );
}

/** Redirect unauthenticated visitors to /login, preserving the intended URL. */
function AuthGuard({ children }: { children: React.ReactNode }) {
  const { user, checking, unavailable } = useAuth();
  const location = useLocation();
  if (checking) {
    // App boot (session check) — same bouncing-cards state as every page.
    return <PageLoading fullscreen />;
  }
  if (!user) {
    if (unavailable) return <SessionRecovery />;
    return <Navigate to="/login" state={{ from: location.pathname + location.search + location.hash }} replace />;
  }
  return <>{children}</>;
}

/** Keep regular divers out of admin review and operations pages. */
function OwnerGuard({ children }: { children: React.ReactNode }) {
  const { user } = useAuth();
  if (!user?.is_admin) {
    return <Navigate to="/dives" replace />;
  }
  return <>{children}</>;
}

/** Logged-in visitors never need the auth pages. */
function AnonymousOnly({ children }: { children: React.ReactNode }) {
  const { user, checking, unavailable } = useAuth();
  if (checking) {
    return <PageLoading fullscreen />;
  }
  if (user) {
    return <Navigate to="/" replace />;
  }
  if (unavailable) return <SessionRecovery />;
  return <>{children}</>;
}

function SessionRecovery() {
  const { refresh } = useAuth();
  const { t } = useTranslation();
  return <div className="flex min-h-screen flex-col items-center justify-center gap-4 px-4 text-center">
    <p role="status">{t("login.sessionCheckUnavailable")}</p>
    <button type="button" className="touch-target border border-app-accent px-4" onClick={() => void refresh()}>
      {t("common.retry")}
    </button>
  </div>;
}

/** Feature off (SHARED_SESSIONS_ENABLED): session videos fall back to the Library. */
function SessionVideosGate({ children }: { children: React.ReactNode }) {
  const { user } = useAuth();
  return user?.features?.shared_sessions === true ? <>{children}</> : <Navigate to="/dives" replace />;
}

/** Feature off: /calendar behaves like any unknown route (Library). */
function CalendarGate() {
  const { user } = useAuth();
  // Keyed by account: switching accounts never shows the previous account's calendar state.
  return user?.features?.calendar === true ? <CalendarPage key={user.user_id} /> : <Navigate to="/dives" replace />;
}

function Router() {
  return (
    <Routes>
      <Route path="/share/:shareId" element={<RouteErrorBoundary><Suspense fallback={<PageLoading fullscreen />}><SharedDive /></Suspense></RouteErrorBoundary>} />
      <Route path="/share/session/:shareId" element={<RouteErrorBoundary><Suspense fallback={<PageLoading fullscreen />}><SharedSession /></Suspense></RouteErrorBoundary>} />
      {/* Design-review mock (fixture data, no backend, no auth): dev build only. */}
      {import.meta.env.DEV && (
        <Route path="/evaluations-demo" element={<RouteErrorBoundary><Suspense fallback={null}><EvaluationDemo /></Suspense></RouteErrorBoundary>} />
      )}
      <Route path="/claim" element={<RouteErrorBoundary><Suspense fallback={<PageLoading fullscreen />}><Claim /></Suspense></RouteErrorBoundary>} />
      <Route path="/react" element={<RouteErrorBoundary><Suspense fallback={<PageLoading fullscreen />}><EmailReaction /></Suspense></RouteErrorBoundary>} />
      {/* Invitation landing: public like /claim — the friend has no account yet. */}
      <Route path="/invite" element={<RouteErrorBoundary><Suspense fallback={<PageLoading fullscreen />}><Invite /></Suspense></RouteErrorBoundary>} />
      {/* Login / register live outside the Layout and need no auth */}
      <Route
        path="/login"
        element={
          <AnonymousOnly>
            <Login />
          </AnonymousOnly>
        }
      />
      <Route
        path="/register"
        element={
          <AnonymousOnly>
            <Register />
          </AnonymousOnly>
        }
      />

      {/* All other routes require a live session */}
      <Route
        path="*"
        element={
          <AuthGuard>
            <WhatsNewProvider><NotificationsProvider><MessagesUnreadProvider><Layout>
              <RouteErrorBoundary>
              <Suspense fallback={<PageLoading />}>
                <Routes>
                  <Route path="/" element={<RootRedirect />} />
                  <Route path="/dashboard" element={<OwnerGuard><Dashboard /></OwnerGuard>} />
                  <Route path="/journey" element={<OwnerGuard><Journey /></OwnerGuard>} />
                  <Route path="/analytics" element={<OwnerGuard><Analytics /></OwnerGuard>} />
                <Route path="/dives" element={<Dives />} />
                <Route path="/dives/for-you" element={<ForYou />} />
                <Route path="/compare" element={<Compare />} />
                <Route path="/evaluations" element={<Evaluations />} />
                <Route path="/series" element={<SeriesPage />} />
                <Route path="/series/:seriesId" element={<SeriesPage />} />
                <Route path="/calendar/*" element={<CalendarGate />} />
                <Route path="/dives/analysis/:diveCode" element={<CodeAnalysis />} />
                <Route path="/dives/analysis/:diveCode/details" element={<DiveAnalysis />} />
                  <Route
                    path="/media/representatives"
                    element={<OwnerGuard><RepresentativeMedia /></OwnerGuard>}
                  />
                  <Route
                    path="/media/recall"
                    element={
                      <OwnerGuard>
                        <MediaRecall />
                      </OwnerGuard>
                    }
                  />
                  <Route path="/media/p5-canary" element={<OwnerGuard><P5Canary /></OwnerGuard>} />
                  <Route
                    path="/admin"
                    element={
                      <OwnerGuard>
                        <Admin />
                      </OwnerGuard>
                    }
                  />
                  <Route path="/admin/users/:userId" element={<OwnerGuard><AdminAccount /></OwnerGuard>} />
                  <Route path="/account" element={<Account />} />
                  <Route path="/dd" element={<DDLookup />} />
                  <Route path="/messages" element={<Messages />} />
                  <Route path="/messages/:conversationId" element={<Messages />} />
                  <Route path="/community" element={<Community />} />
                  <Route path="/users/:userId" element={<MemberProfile />} />
                  <Route path="/sessions" element={<OwnerGuard><Sessions /></OwnerGuard>} />
                  <Route path="/session-videos" element={<Navigate to="/dives" replace />} />
                  <Route path="/sessions/shared/:sessionId" element={<SessionVideosGate><SessionVideoPage /></SessionVideosGate>} />
                  <Route path="/session-videos/:videoId" element={<SessionVideosGate><SessionVideoPage /></SessionVideosGate>} />
                  <Route path="/triage" element={<SessionVideosGate><ClipTriage /></SessionVideosGate>} />
                  <Route path="/notifications" element={<Notifications />} />
                  <Route path="/deposits" element={<Deposits />} />
                  <Route path="/deposits/:batchId" element={<Deposits />} />
                  <Route
                    path="/competitions"
                    element={<CompetitionsRedirect />}
                  />
                  <Route path="*" element={<NotFound />} />
                </Routes>
              </Suspense>
              </RouteErrorBoundary>
            </Layout></MessagesUnreadProvider></NotificationsProvider></WhatsNewProvider>
          </AuthGuard>
        }
      />
    </Routes>
  );
}

export default Router;
