import {trainingSessions, formatDuration, type SharedTrainingSession} from "../services/sessionVideosApi";
import PhotosAutosaveBanner from "../components/photos-autosave/PhotosAutosaveBanner";
import { keepMineClip, lastPlayerTab, mineClip, mineClipUrl, MINE_STATE, playerExitSteps, rememberPlayerTab, switchedFeedState, tabSlide, type PlayerTab } from "../utils/playerTabs";
import { PlayerShell } from "../components/clip-viewer/PlayerFeedTabs";
import { canGoBackInApp } from "../utils/historyBack";
import { useLocation, useNavigate, type NavigateOptions } from 'react-router-dom'
import React, { lazy, Suspense, useDeferredValue, useEffect, useMemo, useRef, useState } from "react";
import { loadChunk } from "../utils/chunkLoad";
import { useTranslation } from "react-i18next";
import { appLocale } from "../utils/dateLocale";
import { HelpCircle, ChevronRight, Hash, LayoutGrid, List, RefreshCw, Search, SlidersHorizontal, Sparkles, TrendingUp } from "lucide-react";
import { format, parseISO } from "date-fns";
import { diveTime } from '../utils/diveTime';
import { api } from "../services/api";
import { clearLibraryCache, libraryKey, loadLibraryCache, readLibraryCache } from "../services/libraryCache";
import { useAuth } from "../contexts/AuthContext";
import { usePreservedSearchParams } from "../hooks/usePreservedSearchParams";
import {
  isBareLibraryUrl,
  MAX_RESUME_PAGES,
  mergeLibraryParams,
  readLibraryWorkspace,
  saveLibraryWorkspace,
} from "../hooks/libraryWorkspace";
import { nameSearchCodes } from "../utils/diveNameSearch";
import { divePositionCode } from "../utils/divePosition";
import {
  MODIFIERS,
  PERFORMANCE,
  modifiersFor,
  attemptSummary,
  ratingPhases,
  ratingText,
  performanceClass,
  performanceLabel,
  type Attempt,
} from "../utils/attemptPresentation";
import AddVideos from "../components/AddVideos";
import GettingStarted from "../components/GettingStarted";
import { MobileShellActions } from "../navigation/mobileShellActions";
import DiveThumbnail from "../components/DiveThumbnail";
import CodeCards, { type CodeSort } from "../components/code-analysis/CodeCards";
import ProgressHub from "../components/code-analysis/ProgressHub";
import { getCodeSummaries, peekCodeSummaries, type CodeSummaries } from "../services/codeSummariesApi";
import { LibraryCardGrid } from "../components/LibraryCards";
import { Link } from "react-router-dom";
import { calendarDayUrl, validDate } from "../calendar/model";
import { useCalendarStrings } from "../calendar/useStrings";
import { CalendarDays, X, Gift } from "lucide-react";
import { canAcceptDeposits, listPendingBatches } from "../services/depositsApi";
import { getClipTriageSummary } from "../services/clipTriageApi";
import PageLoading from "../components/PageLoading";
import "./Dives.css";

const ClipViewer = lazy(() => loadChunk(() => import("../components/clip-viewer/ClipViewer")));

type Dive = Attempt;
type Diver = { id: number; display_name: string; is_primary_user: boolean };
type Scope = "self" | "all";
type View = "grid" | "list" | "codes" | "progress";

function appendLibraryPage(current: Dive[], items: Dive[]): Dive[] {
  const loaded = new Set(current.map(dive => dive.id));
  // An individually opened clip may already be pinned outside the page order.
  return [...current, ...items.filter(item => !loaded.has(item.id))]
    .sort((a, b) => Date.parse(b.dive_datetime) - Date.parse(a.dive_datetime) || b.id - a.id);
}

function normalizedHeight(value: string) {
  return value.replace(/\s/g, "").toLowerCase();
}

/** Library period presets: relative windows, explicit in the URL as `period`. */
const PERIODS: Array<[string, number]> = [
  ["30d", 30 * 86400000],
  ["90d", 90 * 86400000],
  ["180d", 180 * 86400000],
  ["365d", 365 * 86400000],
];

function ScoreBadge({ dive }: { dive: Dive }) {
  const { t, i18n } = useTranslation();
  // The surface chip is the letter; hovering (and the Details tab) give the
  // /10 scale and where the logged score actually sits on it.
  return (
    <span
      title={ratingText(dive)}
      className={`inline-flex border px-2 py-1 text-xs font-medium ${performanceClass[dive.performance] || performanceClass.M}`}
    >
      {performanceLabel(dive.performance) || dive.performance}
    </span>
  );
}

type LibraryListEntry = { kind: "session"; session: SharedTrainingSession } | { kind: "dive"; dive: Dive };

function mergeSessionsAndDives(sessions: SharedTrainingSession[], dives: Dive[]): LibraryListEntry[] {
  // Dive order is the backend/fetch order and must not change; sessions
  // (date descending) slot in before the first dive of their day or earlier.
  const sessionsDesc = [...sessions].sort((a, b) => b.date.localeCompare(a.date));
  const entries: LibraryListEntry[] = [];
  let s = 0;
  let emittedDay = "";
  for (const dive of dives) {
    const day = dive.session_date || dive.dive_datetime.slice(0, 10);
    while (s < sessionsDesc.length && sessionsDesc[s].date > day) {
      entries.push({ kind: "session", session: sessionsDesc[s] });
      emittedDay = sessionsDesc[s].date;
      s += 1;
    }
    if (s < sessionsDesc.length && sessionsDesc[s].date === day && sessionsDesc[s].date !== emittedDay) {
      const current = sessionsDesc[s].date;
      while (s < sessionsDesc.length && sessionsDesc[s].date === current) {
        entries.push({ kind: "session", session: sessionsDesc[s] });
        s += 1;
      }
      emittedDay = current;
    }
    entries.push({ kind: "dive", dive });
  }
  while (s < sessionsDesc.length) {
    entries.push({ kind: "session", session: sessionsDesc[s] });
    s += 1;
  }
  return entries;
}

function SessionRow({ session }: { session: SharedTrainingSession }) {
  const { t } = useTranslation();
  return (
    <Link
      to={`/sessions/shared/${session.session_id}`}
      className="grid w-full grid-cols-[4.5rem_minmax(0,1fr)_auto] items-center gap-3 border-b border-app px-3 py-3 text-left hover:bg-app-panel-elevated focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-app-accent sm:grid-cols-[7rem_minmax(0,1fr)_7rem_8rem] sm:px-4"
      aria-label={t("libraryUX.sessionRowAria", { count: session.video_count })}
    >
      <div className="flex aspect-video items-center justify-center overflow-hidden border border-app">
        <span className="rounded-full bg-app-accent px-2 text-xs font-bold text-black">{t("libraryUX.sessionBadge")}</span>
      </div>
      <div className="min-w-0">
        <p className="truncate text-base font-semibold text-app-text">
          {t("libraryUX.sessionVideos", { count: session.video_count })} · {formatDuration(session.total_duration)}
        </p>
        <p className="mt-1 text-xs text-app-muted">
          {format(parseISO(session.date), "d MMM yyyy", { locale: appLocale() })}
        </p>
      </div>
    </Link>
  );
}

function AttemptRow({ dive, onOpen, showDiver = false }: { dive: Dive; onOpen: () => void; showDiver?: boolean }) {  const { t, i18n } = useTranslation();
  return (
    <button
      type="button"
      onClick={onOpen}
      data-attempt-id={dive.id}
      className="grid w-full grid-cols-[4.5rem_minmax(0,1fr)_auto] items-center gap-3 border-b border-app px-3 py-3 text-left hover:bg-app-panel-elevated focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-app-accent sm:grid-cols-[7rem_minmax(0,1fr)_7rem_8rem] sm:px-4"
      aria-label={[t("dives.openAttemptAria", { code: dive.dive_code, date: "" }), showDiver && dive.person_name].filter(Boolean).join(" · ")}
    >
      <div className="aspect-video overflow-hidden border border-app">
        <DiveThumbnail dive={dive} compact />
      </div>
      <div className="min-w-0">
        {showDiver && dive.person_name && (
          <p className="mb-1 truncate text-base font-semibold text-app-text" title={dive.person_name}>{dive.person_name}</p>
        )}
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-mono text-base font-semibold text-app-text">
            {dive.dive_code}
          </span>
          <ScoreBadge dive={dive} />
        </div>
        <p className="mt-1 truncate text-xs text-app-muted">
          {!showDiver && dive.person_name ? `${dive.person_name} · ` : ""}{attemptSummary(dive)}
        </p>
        <p className="mt-1 text-xs text-app-muted sm:hidden">
          {format(diveTime(dive.dive_datetime), "d MMM yyyy · HH:mm", { locale: appLocale() })}
        </p>
      </div>
      <div className="hidden text-sm font-semibold text-app-text sm:block">
        {ratingPhases(dive) ?? performanceLabel(dive.performance)}
      </div>
      <div className="hidden text-right text-xs text-app-muted sm:block">
        {format(diveTime(dive.dive_datetime), "d MMM yyyy", { locale: appLocale() })}
        <br />
        {format(diveTime(dive.dive_datetime), "HH:mm", { locale: appLocale() })}
      </div>
      <ChevronRight className="h-5 w-5 text-app-muted sm:hidden" />
    </button>
  );
}

// What members type, as the terms below: the app says "Synchro" and "Parfait",
// the captions "SYNC" and "P". Accents are optional.
const SEARCH_WORDS: Record<string, string> = {
  SYNCHRO: "SYNC", SYNCHROS: "SYNC", SYNCHRONISE: "SYNC",
  PARFAIT: "P", PERFECT: "P", BON: "G", GOOD: "G", MOYEN: "M", MEDIUM: "M", MANQUE: "F", FAILED: "F",
};

function parseSearch(value: string) {
  const tokens = value.toUpperCase().trim().split(/\s+/).filter(Boolean)
    .map((token) => SEARCH_WORDS[token.normalize("NFD").replace(/[\u0300-\u036f]/g, "")] ?? token);
  const code = tokens.find((token) => /^\d{3,4}[ABCD]?$/.test(token)) || "";
  const height = tokens.find((token) => /^\d{1,2}(?:\.5)?M$/.test(token)) || "";
  const sync = tokens.includes("SYNC")
    ? true
    : tokens.includes("INDIVIDUAL")
      ? false
      : null;
  const modifiers = tokens.filter(
    (token): token is (typeof MODIFIERS)[number] =>
      (MODIFIERS as readonly string[]).includes(token),
  );
  const performance =
    tokens.find((token): token is (typeof PERFORMANCE)[number] =>
      (PERFORMANCE as readonly string[]).includes(token),
    ) || "";
  // Bare A/B/C/D tokens are also valid performance values. Position wording is
  // therefore intentionally natural-language only in library search.
  const positionToken = tokens.find((token) =>
    ["STRAIGHT", "PIKE", "TUCK", "FREE"].includes(token),
  );
  const position = positionToken ? divePositionCode(positionToken) || "" : "";
  const known = new Set([
    code,
    height,
    ...modifiers,
    performance,
    position,
    "STRAIGHT",
    "PIKE",
    "TUCK",
    "FREE",
    "SYNC",
    "INDIVIDUAL",
  ]);
  const text = tokens.filter((token) => !known.has(token)).join(" ");
  return { code, height, sync, modifiers, performance, position, text };
}

function TriageHeaderButton() {
  const { user } = useAuth();
  const { t } = useTranslation();
  const [count, setCount] = useState(0);
  const enabled = user?.features?.shared_sessions === true;

  useEffect(() => {
    if (!enabled) { setCount(0); return; }
    const controller = new AbortController();
    getClipTriageSummary(controller.signal)
      .then((sum) => {
        if (!controller.signal.aborted && sum.can_manage) {
          setCount(sum.pending_count + sum.incomplete_count);
        }
      })
      .catch(() => {});
    return () => controller.abort();
  }, [enabled, user?.user_id]);

  if (!enabled || count <= 0) return null;
  return (
    <Link
      to="/triage"
      className="library-triage-link touch-target inline-flex shrink-0 items-center justify-center gap-2 whitespace-nowrap rounded-full border border-app-accent/60 bg-app-accent-soft px-3.5 text-sm font-semibold text-app-text hover:border-app-accent sm:rounded-xl"
      aria-label={t("clipTriage.headerButtonAria", { count })}
    >
      <span>{t("clipTriage.headerButton")}</span>
      <span className="rounded-full bg-app-accent px-1.5 py-px font-mono text-xs font-bold text-black">{count}</span>
    </Link>
  );
}

// Recreate local UI state when account/access bindings change; old attempts
// must not remain visible for a render while an effect resets their list.
export default function Dives() {
  const { user } = useAuth();
  return <DiveLibrary key={libraryKey(user) ?? 'anonymous'} />;
}

export function PendingBanner() {
  const { user } = useAuth();
  const { t } = useTranslation();
  const [count, setCount] = useState<number | null>(null);
  useEffect(() => {
    let live = true;
    listPendingBatches()
      .then((rows) => {
        if (live) setCount(rows.filter((row) => canAcceptDeposits(user, row.diver_id)).reduce((sum, row) => sum + (row.pending || 0), 0));
      })
      .catch(() => {
        if (live) setCount(0);
      });
    return () => {
      live = false;
    };
  }, [user]);
  if (!count) return null;
  return (
    <Link
      to="/deposits"
      className="mt-3 flex items-center gap-3 border border-app-accent bg-app-panel px-4 py-3"
    >
      <Gift className="h-5 w-5 shrink-0 text-app-accent" aria-hidden />
      <span className="text-sm font-medium text-app-text">
        {t("deposits.banner", { count })}
      </span>
      <span className="ml-auto text-sm font-semibold text-app-accent">{t("deposits.bannerCta")} →</span>
    </Link>
  );
}

function DiveLibrary() {
  const { t } = useTranslation();
  const [searchParams, setSearchParams] = usePreservedSearchParams();
  const location = useLocation();
  const navigate = useNavigate();
  const { user } = useAuth();
  const [sharedSessions, setSharedSessions] = useState<SharedTrainingSession[]>([]);
  const [sessionsCursor, setSessionsCursor] = useState<number|null>(null);
  // Whether the first sessions page has answered: until then (or after a
  // failed read) a null cursor says nothing about the end of the list.
  const [sessionsKnown, setSessionsKnown] = useState(false);
  useEffect(()=>{let live=true; setSessionsKnown(false); if(user?.features?.shared_sessions) trainingSessions().then(d=>{if(live){setSharedSessions(d.items);setSessionsCursor(d.next_cursor);setSessionsKnown(true)}}).catch(()=>{}); return()=>{live=false}},[user?.user_id,user?.features?.shared_sessions]);
  const calendar = useCalendarStrings();
  const sessionParam = searchParams.get("session") || "";
  const sessionId = /^[1-9]\d{0,9}$/.test(sessionParam) ? Number(sessionParam) : undefined;
  const day = searchParams.get("day") || "";
  const selectionLabel = searchParams.get("dayOnly") === "1" ? calendar.t.dayClips : t("libraryUX.sessionBadge");
  const query = searchParams.get("q") || "";
  const deferredQuery = useDeferredValue(query);
  const scope = (searchParams.get("scope") || ((!user || user.is_admin) ? "self" : "all")) as Scope;
  const heightFilter = searchParams.get("height") || "";
  const contextFilter = searchParams.get("context") || "";
  const performanceFilter = searchParams.get("performance") || "";
  const modifiers = (searchParams.get("modifiers") || "")
    .split(",")
    .filter(Boolean);
  const view = (searchParams.get("view") || "grid") as View;
  const period = PERIODS.some(([key]) => key === searchParams.get("period"))
    ? (searchParams.get("period") as string)
    : "";
  // Content-type filter: the feed mixes "Séance" bundles (shared session
  // recordings) with individual dives. `content` narrows it to one kind;
  // anything else (including legacy foreign values) means both.
  const contentParam = sessionId ? "dives" : searchParams.get("content") || "";
  const contentType =
    contentParam === "sessions" || contentParam === "dives" ? contentParam : "";
  const periodFrom = useMemo(() => {
    const preset = PERIODS.find(([key]) => key === period);
    if (!preset) return "";
    // Naive UTC midnight so the naive dive_datetime comparison stays valid;
    // the window is re-anchored per mount, never stored as an absolute date.
    return new Date(Date.now() - preset[1]).toISOString().slice(0, 10) + "T00:00:00";
  }, [period]);
  const clipParam = searchParams.get("clip") || "";
  const clipRef = useRef(clipParam);
  clipRef.current = clipParam;
  const parsed = useMemo(() => parseSearch(deferredQuery), [deferredQuery]);
  // Figure-name words resolve to exact codes over the whole authorized
  // scope (not just the loaded page); position/height/sync words already
  // reuse the structured filters above, so only leftover words run here.
  const nameMatch = useMemo(() => nameSearchCodes(parsed.text), [parsed.text]);
  const pageParams = {
    limit: 100, diver_scope: scope,
    ...(sessionId ? { session_id: sessionId } : {}),
    height: heightFilter || parsed.height.toLowerCase(),
    performance: performanceFilter || parsed.performance,
    code_prefix: parsed.code, search_text: parsed.text, position_filter: parsed.position,
    ...(contextFilter ? { sync_filter: contextFilter === 'sync' } : parsed.sync !== null ? { sync_filter: parsed.sync } : {}),
    modifier_filter: [...new Set([...modifiers, ...parsed.modifiers])].join(','),
    ...(periodFrom ? { date_from: periodFrom } : {}),
    ...(nameMatch.status === "match" && nameMatch.codes.length > 0 ? { code_filter: nameMatch.codes.join(',') } : {}),
  };
  const pageParamsKey = JSON.stringify(pageParams);
  // Code cards and progress aggregate the whole filtered Library, not the loaded pages.
  const { limit: _limit, ...codeParams } = pageParams;
  const codeParamsKey = JSON.stringify(codeParams);
  const aggregated = view === "codes" || view === "progress";
  const accessKey = libraryKey(user);
  const [codeSummaries, setCodeSummaries] = useState<CodeSummaries | null>(() => peekCodeSummaries(codeParams, accessKey));
  const [codeSummaryError, setCodeSummaryError] = useState(false);
  const codeSort = (["recent", "volume", "progress"].includes(searchParams.get("sort") || "") ? searchParams.get("sort") : "recent") as CodeSort;

  const cacheKey = accessKey ? JSON.stringify([accessKey, "paged", pageParamsKey]) : null;
  const cached = useMemo(() => readLibraryCache(cacheKey), [cacheKey]);
  const [dives, setDives] = useState<Dive[]>(cached?.dives ?? []);
  const [divers, setDivers] = useState<Diver[]>(cached?.divers ?? []);
  const [loading, setLoading] = useState(!cached);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [shown, setShown] = useState(48);
  const [nextCursor, setNextCursor] = useState<string | null>(cached?.nextCursor ?? null);
  const [loadingMore, setLoadingMore] = useState(false);
  const pageGeneration = useRef(0);
  const loadedAccessKey = useRef(accessKey);
  const hasLoadedLibrary = useRef(Boolean(cached));
  // Key whose rows are currently mounted (matches the fetch effect's key
  // after a successful load or a matching snapshot; null while a different
  // filter's rows are still on screen). Gates the workspace scroll anchor
  // and period screening decisions.
  const loadedKeyRef = useRef<string | null>(null);
  // Cross-rubrique workspace memory (see hooks/libraryWorkspace): restore a
  // bare /dives mount once, never deep links with explicit filters.
  const workspaceRestorePending = useRef<number | null>(null);
  const workspaceRestoreKeyRef = useRef<string | null>(null);
  const workspaceConsumed = useRef(false);
  const workspaceParamsRef = useRef<URLSearchParams | null>(null);
  workspaceParamsRef.current = searchParams;
  // Bounded reprise of a paginated depth: the anchor is a real row id, never
  // a snapshot of rows (nothing unlimited is stored, the walk is capped).
  const resumedPagesPending = useRef<{ anchor: number | null; pages: number } | null>(null);
  // True while a resumed-depth walk is in flight: the scroll anchor stays
  // pending until the walk's last page lands. The ref is the synchronous
  // gate for render-time checks; the tick state re-runs the scroll effect
  // when the walk releases the anchor (the final pages may have committed
  // while the walk was still finishing).
  const resumeWalkingRef = useRef(false);
  const [resumeWalkingTick, setResumeWalkingTick] = useState(0);
  const resumeDepthPending = resumedPagesPending;
  const pagesHostedRef = useRef(1);
  const divesMirrorRef = useRef<Dive[]>(cached?.dives ?? []);
  useEffect(() => { divesMirrorRef.current = dives; }, [dives]);
  useEffect(() => {
    workspaceConsumed.current = false;
    return () => {
      // Leaving the Library saves the working state for this tab + account,
      // plus the bounded reprise hint (anchor row + pages already loaded).
      if (workspaceParamsRef.current && !workspaceParamsRef.current.has("session") && user !== undefined) {
        const anchor = divesMirrorRef.current.length ? divesMirrorRef.current[divesMirrorRef.current.length - 1].id : null;
        saveLibraryWorkspace(user, workspaceParamsRef.current, window.scrollY ?? 0,
          pagesHostedRef.current > 1 ? { anchor, pages: pagesHostedRef.current } : null);
      }
      workspaceParamsRef.current = null;
    };
    // Re-arm only when the account binding changes; the cleanup runs on
    // unmount and on identity re-key (Dives is keyed by libraryKey).
  }, [accessKey]);
  const [playbackRate, setPlaybackRate] = useState(1);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const scrollAnchorRef = useRef<number | null>(null);
  const viewerReturnAttemptRef = useRef<number | null>(null);

  const update = (
    patch: Record<string, string | null>,
    options?: NavigateOptions,
  ) => {
    const next = new URLSearchParams(searchParams);
    Object.entries(patch).forEach(([key, value]) =>
      value ? next.set(key, value) : next.delete(key),
    );
    setSearchParams(next, { state: location.state, ...options, replace: options?.replace ?? true });
  };

  // The content filter shapes the feed views only: entering the aggregated
  // ones (Codes/Progress — dive summaries) clears it, so the filter state
  // always matches what the view displays. An explicit ?content= deep link
  // normalizes the same way.
  useEffect(() => {
    if (aggregated && contentType && !sessionId) update({ content: null });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [aggregated, contentType, sessionId]);

  useEffect(() => {
    let active = true;
    pageGeneration.current++;
    setLoadingMore(false);
    // A bare /dives arrival carries no Library state in its URL: one stored
    // workspace (this tab + account) is restored instead of silently
    // resetting filters, view and scroll depth. Explicit URLs win.
    if (!workspaceConsumed.current) {
      workspaceConsumed.current = true;
      const stored = readLibraryWorkspace(user);
      // A clip deep link is an explicit entry: keep its semantics intact.
      if (stored && isBareLibraryUrl(searchParams) && !searchParams.has("clip")) {
        const merged = mergeLibraryParams(searchParams, stored);
        workspaceRestorePending.current = stored.scrollY;
        resumeDepthPending.current = stored.resume ?? null;
        if (merged.toString() !== searchParams.toString()) {
          setSearchParams(merged, { replace: true, preventScrollReset: true });
          // Presentation-only restores (view, sort) leave the query keys,
          // so the effect would otherwise never run again: re-run it once
          // with the merged URL in place, and let it fetch from there.
          setReloadKey(k => k + 1);
          return;
        }
      }
    }
    // The restored anchor may only be consumed once the RESTORED key's rows
    // are the ones mounted — never on a stale other-key cache or on a row
    // set from a different filter.
    if (workspaceRestorePending.current !== null && workspaceRestoreKeyRef.current === null) {
      workspaceRestoreKeyRef.current = cacheKey;
    }
    const snapshot = readLibraryCache(cacheKey);
    const accountChanged = loadedAccessKey.current !== accessKey;
    loadedAccessKey.current = accessKey;
    if (accountChanged) hasLoadedLibrary.current = false;
    // Keep the same-account matching cards mounted while filters refresh;
    // unmounting a card between pointer-down/up drops its open action.
    if (snapshot || accountChanged) {
      setDives(snapshot?.dives ?? []);
      setDivers(snapshot?.divers ?? []);
      // A matching snapshot means what is mounted belongs to this key; a
      // missed key leaves the previously-mounted rows from another key, and
      // the workspace scroll anchor must never consume them.
      loadedKeyRef.current = snapshot ? cacheKey : null;
    }
    setNextCursor(snapshot?.nextCursor ?? null);
    // An empty result is still a loaded library. Keep its filter-reset action
    // mounted during refresh too, so a pending query cannot swallow the click.
    setLoading(!snapshot && !hasLoadedLibrary.current);
    setError(null);
    loadLibraryCache(cacheKey, async () => {
      const [diveResponse, diverResponse] = await Promise.all([
        api.get("/api/v1/dives/library", { params: pageParams }),
        api.get("/api/v1/divers"),
      ]);
      return { dives: Array.isArray(diveResponse.data) ? diveResponse.data : diveResponse.data.items,
        nextCursor: diveResponse.data.next_cursor ?? null, divers: diverResponse.data };
    })
      .then(({ dives, divers, nextCursor }) => {
        if (active) {
          hasLoadedLibrary.current = true;
          // What is (about to be) mounted belongs to this key: the workspace
          // scroll anchor and the period screening key off this.
          loadedKeyRef.current = cacheKey;
          pagesHostedRef.current = 1;
          // A direct-link clip resolved while this refresh was in flight must survive it.
          setDives(current => {
            const pinned = current.find(dive => String(dive.id) === clipRef.current && !dives.some(item => item.id === dive.id));
            return pinned ? [...dives, pinned] : dives;
          });
          setDivers(divers);
          setNextCursor(nextCursor ?? null);
          setError(null);
          // Bounded depth reprise, once per restored mount, after page 1:
          // re-reads the remembered pages, never more, never a snapshot.
          const depth = resumedPagesPending.current;
          resumedPagesPending.current = null;
          if (depth) {
            // A fresh cache hit already CONTAINS the remembered anchor row
            // (its rows end at the snapshot's own nextCursor): replaying
            // pages from there would fetch beyond the remembered depth and
            // then discard the saved scroll position. The skip checks THE
            // LOADED VERSION'S OWN rows (loadedKeyRef === this pass' key —
            // the response that shared the `dives` closure), never a stale
            // other-key closure: an anchor among later pages keeps the
            // bounded cold replay (finding cc205dbf).
            const anchorCached = loadedKeyRef.current === cacheKey
              && depth.anchor !== null
              && dives.some(item => item.id === depth.anchor);
            if (!anchorCached) {
              // The scroll anchor stays PENDING while the walk proceeds (the
              // scroll effect skips the consumption); the anchor is released
              // when the walk finishes — or explicitly discarded when the
              // remembered row fell beyond the bounded replay (new arrivals
              // pushed it deeper): the restored rows are a different range
              // than the saved position, so the saved scroll has no meaning.
              resumeWalkingRef.current = true;
              // The UI re-renders NOW so the manual control already reads
              // its disabled serialization state during the walk.
              setResumeWalkingTick(t => t + 1);
              void resumeDepth(depth, nextCursor ?? null).then(result => {
                if (!result.anchorReached) {
                  // Every not-re-reached outcome — a failed walk (after its
                  // bounded retry) and a superseded one alike — forfeits
                  // the restore EXPLICITLY: the clamp must never run
                  // against partial page-1 content (finding 04fb83ad).
                  workspaceRestorePending.current = null;
                  workspaceRestoreKeyRef.current = null;
                }
              }).finally(() => { resumeWalkingRef.current = false; setResumeWalkingTick(t => t + 1); });
            }
          }
        }
      })
      .catch(() => {
        if (active) setError(snapshot ? t("dives.errorSaved") : t("dives.errorLoad"));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
    // Bounded listeners by design: the identity guard comes from the Dives
    // re-key, period/name filters recompute pageParamsKey themselves.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reloadKey, cacheKey, pageParamsKey]);

  // Restored scroll depth lands after the restored (cached or fetched) page
  // has painted; clamped to the current content height. The anchor waits for
  // the restored key's own rows: consuming it on the bare key's stale cache
  // or another filter's rows would scroll against content about to change.
  // A resume walk ALSO holds the anchor: pages keep arriving after page 1
  // until the remembered depth is re-reached, so the clamp runs on the full
  // restored content instead of page 1's slice.
  useEffect(() => {
    if (loading || workspaceRestorePending.current === null) return;
    // BOTH keys must be ASSIGNED: null === null would "match" and consume
    // the anchor against the STALE pre-restore rows (a bare-URL pass whose
    // merge redirects to the restored filters mounts its own earlier cache
    // rows — the anchor must not clamp there, finding cc205dbf).
    if (!workspaceRestoreKeyRef.current) return;
    if (resumeWalkingRef.current) return;
    if (loadedKeyRef.current !== workspaceRestoreKeyRef.current) return;
    const anchor = workspaceRestorePending.current;
    workspaceRestorePending.current = null;
    workspaceRestoreKeyRef.current = null;
    requestAnimationFrame(() => {
      const max = Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
      window.scrollTo(0, Math.min(anchor, max));
    });
    // `dives` identity (not length): an equal-length refreshed page must
    // still re-run this check so the anchor can be consumed on it. The
    // walking tick re-runs the check when the resume releases the anchor
    // (the last page's commit can precede the walk's own completion).
  }, [loading, dives, resumeWalkingTick]);

  useEffect(() => {
    if (!aggregated) return;
    let live = true;
    setCodeSummaries(peekCodeSummaries(codeParams, accessKey));
    setCodeSummaryError(false);
    getCodeSummaries(codeParams, accessKey)
      .then((data) => { if (live) setCodeSummaries(data); })
      .catch(() => { if (live) setCodeSummaryError(true); });
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [aggregated, codeParamsKey, reloadKey, accessKey]);

  const loadMore = async () => {
    // A resume walk is consuming the live cursor: manual loading stands
    // down until it finishes, or both paths could re-host the same page
    // and the out-of-order completion would rewind nextCursor / miscount
    // the depth (finding 736422cd).
    if (loadingMore || resumeWalkingRef.current || !nextCursor) return;
    const epoch = pageGeneration.current;
    setLoadingMore(true);
    try {
      const response = await api.get('/api/v1/dives/library', { params: { ...pageParams, cursor: nextCursor } });
      if (epoch !== pageGeneration.current) return;
      const items: Dive[] = response.data.items;
      setDives(current => appendLibraryPage(current, items));
      setNextCursor(response.data.next_cursor);
      setShown(count => count + 100);
      pagesHostedRef.current += 1;
      setError(null);
    } catch {
      if (epoch === pageGeneration.current) setError(t('dives.errorLoad'));
    } finally {
      if (epoch === pageGeneration.current) setLoadingMore(false);
    }
  };

  // Bounded reprise of a remembered pagination depth (discovery profil 4:
  // the "Load more dives" depth was lost on every return). Re-reads at most
  // MAX_RESUME_PAGES server pages — the already-loaded depth, keyed on the
  // live cursor like the manual control — never re-charging the whole
  // history and never storing a single row.
  const resumeDepth = async (depth: { anchor: number | null; pages: number }, initialCursor: string | null | undefined): Promise<{ anchorReached: boolean; current: boolean }> => {
    const epoch = pageGeneration.current;
    let cursor: string | null = initialCursor ?? null;
    const target = Math.min(depth.pages, MAX_RESUME_PAGES);
    // The saved anchor is the OLDEST row of the remembered depth: new
    // arrivals shift it deeper, so the bounded replay may land short of it.
    // The walk watches for the anchor row and reports explicitly whether
    // the remembered position was re-reached within the cap.
    let anchorReached = depth.anchor === null;

    const hostPage = (items: Dive[]) => {
      setDives(current => appendLibraryPage(current, items));
      setShown(count => count + 100);
      pagesHostedRef.current += 1;
    };
    // One page read, retried AT MOST ONCE: a transient drop must not cost
    // the whole restored depth (the same one-retry precedent as the route
    // loaders). A second failure surfaces the error; the caller then
    // discards the anchor explicitly instead of clamping against partial
    // content (finding 04fb83ad).
    const readPage = async (atCursor: string): Promise<{ items: Dive[]; next: string | null } | 'failed' | 'superseded'> => {
      try {
        const response = await api.get('/api/v1/dives/library', { params: { ...pageParams, cursor: atCursor } });
        if (epoch !== pageGeneration.current) return 'superseded';
        return { items: response.data.items, next: response.data.next_cursor as string | null };
      } catch {
        if (epoch !== pageGeneration.current) return 'superseded';
      }
      // The decisive re-run of the SAME page (bounded, once).
      try {
        const response = await api.get('/api/v1/dives/library', { params: { ...pageParams, cursor: atCursor } });
        if (epoch !== pageGeneration.current) return 'superseded';
        return { items: response.data.items, next: response.data.next_cursor as string | null };
      } catch {
        if (epoch === pageGeneration.current) setError(t('dives.errorLoad'));
        return 'failed';
      }
    };

    for (let page = 1; page < target && cursor; page++) {
      if (epoch !== pageGeneration.current) return { anchorReached, current: false };
      const outcome = await readPage(cursor);
      if (outcome === 'superseded') return { anchorReached, current: false };
      if (outcome === 'failed') {
        // A failed walk did NOT re-reach the anchor: the caller discards.
        if (epoch === pageGeneration.current) setError(t('dives.errorLoad'));
        return { anchorReached: false, current: epoch === pageGeneration.current };
      }
      hostPage(outcome.items);
      cursor = outcome.next;
      // The manual control continues from the resume's deepest page, not
      // from the first resume's anchor: otherwise "Load more" re-fetches
      // the pages the resume already hosted.
      if (epoch === pageGeneration.current) setNextCursor(cursor ?? null);
      if (!anchorReached && depth.anchor !== null && outcome.items.some(item => item.id === depth.anchor)) {
        // The remembered position re-reached: the depth IS restored; no
        // point fetching pages the user had never reached.
        return { anchorReached: true, current: true };
      }
    }
    return { anchorReached, current: epoch === pageGeneration.current };
  };

  // Direct links can target an older page. Resolve that one authorized dive,
  // then let the existing filters decide whether the viewer may show it.
  const [resolvingClip, setResolvingClip] = useState(false);
  const [resolvedClip, setResolvedClip] = useState('');
  useEffect(() => {
    if (!clipParam || loading || dives.some(dive => String(dive.id) === clipParam)) return;
    if (!/^[1-9][0-9]*$/.test(clipParam)) { setResolvedClip(clipParam); return; }
    let live = true;
    setResolvingClip(true);
    setResolvedClip('');
    api.get(`/api/v1/dives/${clipParam}`).then(response => {
      if (live && response.data?.id) setDives(current => current.some(d => d.id === response.data.id) ? current : [...current, response.data]);
    }).catch(() => {}).finally(() => { if (live) { setResolvingClip(false); setResolvedClip(clipParam); } });
    return () => { live = false; };
  }, [clipParam, loading, cacheKey]);

  const primaryId = divers.find((diver) => diver.is_primary_user)?.id;
  const scopeChosen = searchParams.has("scope");
  const filtered = useMemo(
    () =>
      dives.filter((dive) => {
        // Sessions-only view: every dive entry leaves the feed (AND
        // composition — the other filters keep applying to what remains).
        if (contentType === "sessions" || dive.is_lineup) return false;
        if (sessionId && dive.session_id !== sessionId) return false;
        // A link to one dive opens it, whoever dived: only an explicit
        // "My dives" may leave it out.
        const linked = String(dive.id) === clipParam && !scopeChosen;
        if (scope === "self" && !linked) {
          // A synchro belongs to both partners, whoever it is stored under.
          const mine = (id: number | null | undefined) => id != null && user?.divers.some(binding => binding.access_kind === 'OWNER' && binding.diver_id === id);
          if (user && !mine(dive.diver_id) && !dive.divers?.some(person => mine(person.diver_id))) return false;
          if (!user && primaryId && dive.diver_id !== primaryId) return false;
        }
        if (
          heightFilter &&
          normalizedHeight(dive.height) !== normalizedHeight(heightFilter)
        )
          return false;
        if (contextFilter === "sync" && !dive.is_sync) return false;
        if (contextFilter === "individual" && dive.is_sync) return false;
        if (performanceFilter && dive.performance !== performanceFilter)
          return false;
        // Same date bound as the API (`date_from`, naive strings compare
        // lexicographically): rows mounted from a previous period's page
        // (the deliberate keep-mounted refresh) or a pinned deep link must
        // never stay visible or open in the viewer while a period is set.
        if (periodFrom && dive.dive_datetime < periodFrom) return false;
        const diveModifiers = modifiersFor(dive);
        if (
          modifiers.some(
            (modifier) =>
              !diveModifiers.includes(modifier as (typeof MODIFIERS)[number]),
          )
        )
          return false;
        if (
          parsed.code &&
          !dive.dive_code.toUpperCase().startsWith(parsed.code)
        )
          return false;
        if (
          parsed.height &&
          normalizedHeight(dive.height) !== normalizedHeight(parsed.height)
        )
          return false;
        if (parsed.sync !== null && dive.is_sync !== parsed.sync) return false;
        if (parsed.performance && dive.performance !== parsed.performance)
          return false;
        if (
          parsed.position &&
          divePositionCode(dive.position, dive.dive_code) !== parsed.position
        )
          return false;
        if (
          parsed.modifiers.some((modifier) => !diveModifiers.includes(modifier))
        )
          return false;
        if (parsed.text) {
          // Same OR-composition as the API: phrase on code/caption/notes OR
          // figure-name codes derived from the shared catalog. Captions are
          // frequently empty, so names must count on their own.
          const phrase = `${dive.dive_code} ${dive.raw_caption || ""} ${
            dive.notes || ""
          }`.toUpperCase();
          const names = [dive.person_name, ...(dive.divers ?? []).flatMap((person) => [person.display_name, person.diver_name])];
          const byDiver = parsed.text.length > 1 && names.some((name) => name?.toUpperCase().includes(parsed.text));
          const byName =
            nameMatch.status === "match" &&
            nameMatch.codes.includes(dive.dive_code.toUpperCase());
          if (!phrase.includes(parsed.text) && !byName && !byDiver) return false;
        }
        return true;
      }),
    [
      dives,
      sessionId,
      scope,
      primaryId,
      user,
      heightFilter,
      contextFilter,
      performanceFilter,
      modifiers,
      parsed,
      nameMatch,
      periodFrom,
      contentType,
      clipParam,
      scopeChosen,
    ],
  );
  useEffect(() => {
    setShown(48);
  }, [
    deferredQuery,
    sessionId,
    scope,
    heightFilter,
    contextFilter,
    performanceFilter,
    modifiers.join(","),
    period,
    contentType,
  ]);

  // The viewer is derived from the URL: `clip` holds the selected attempt id.
  // Selection is only valid inside the current filtered result set, so a
  // filter change that excludes the clip closes the viewer automatically.
  const selected =
    clipParam && filtered.some((dive) => String(dive.id) === clipParam)
      ? filtered.find((dive) => String(dive.id) === clipParam) || null
      : null;

  // Extend the viewer's navigation window before it reaches a page boundary.
  useEffect(() => {
    if (selected && nextCursor && !loadingMore && !resumeWalkingRef.current && filtered.findIndex(dive => dive.id === selected.id) >= filtered.length - 3) void loadMore();
  }, [selected?.id, nextCursor, filtered.length, loadingMore]);

  // Stale/invalid clip identity (bad id, removed attempt, direct stale link):
  // clear it non-destructively so the Library stays usable.
  useEffect(() => {
    if (!clipParam || loading || error || resolvingClip ||
        (!dives.some(dive => String(dive.id) === clipParam) && resolvedClip !== clipParam)) return;
    if (!filtered.some((dive) => String(dive.id) === clipParam)) {
      update({ clip: null });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clipParam, loading, error, filtered, resolvingClip, resolvedClip]);

  // Deterministic Library scroll restoration for the review loop: the anchor
  // is captured when a clip is opened and restored when the viewer closes
  // (browser Back or the close control).
  useEffect(() => {
    if (selected) return;
    if (scrollAnchorRef.current !== null) {
      const anchor = scrollAnchorRef.current;
      scrollAnchorRef.current = null;
      requestAnimationFrame(() => window.scrollTo(0, anchor));
    }
  }, [selected]);

  // Focus lifecycle: return focus to the originating Library card when the
  // viewer closes, so keyboard users are not dropped at the document body.
  // If the originating card no longer exists (filters changed, attempt
  // removed), fall back to the Library search input — never scroll the
  // page unexpectedly.
  useEffect(() => {
    if (selected) return;
    const attemptId = viewerReturnAttemptRef.current;
    if (attemptId === null) return;
    viewerReturnAttemptRef.current = null;
    requestAnimationFrame(() => {
      // Grid mode renders both desktop cards and mobile tiles; pick the
      // one that is actually displayed.
      const matches = [
        ...document.querySelectorAll<HTMLElement>(
          `[data-attempt-id="${attemptId}"]`,
        ),
      ];
      const card =
        matches.find((element) => element.getClientRects().length > 0) ||
        matches[0];
      if (card) {
        card.focus({ preventScroll: true });
        return;
      }
      document
        .querySelector<HTMLInputElement>('input[data-dives-search]')
        ?.focus({ preventScroll: true });
    });
  }, [selected]);

  const openClip = (dive: Dive) => {
    if (scrollAnchorRef.current === null) {
      scrollAnchorRef.current = window.scrollY;
    }
    viewerReturnAttemptRef.current = dive.id;
    // Only local opens create a known Library entry to return to. Links from
    // profiles/messages and deep links keep their own history semantics.
    update({ clip: String(dive.id) }, { replace: false, state: {
      ...location.state,
      libraryViewerOrigin: location.pathname + (searchParams.size ? `?${searchParams}` : ''),
    } });
  };
  const openClipId = (id: number) => {
    const known = dives.find((dive) => dive.id === id);
    if (known) { openClip(known); return; }
    if (scrollAnchorRef.current === null) scrollAnchorRef.current = window.scrollY;
    viewerReturnAttemptRef.current = id;
    update({ clip: String(id) }, { replace: false, state: {
      ...location.state,
      libraryViewerOrigin: location.pathname + (searchParams.size ? `?${searchParams}` : ''),
    } });
  };
  const moveToClip = (dive: Dive) => {
    if (playerTabs) keepMineClip(dive.id);
    update({ clip: String(dive.id) });
  };
  // Reached from the player's "Mes plongeons" tab: the tabs stay, and "Pour
  // vous" resumes the For You feed where it was.
  const playerTabs = Boolean((location.state as { playerTabs?: boolean } | null)?.playerTabs);
  // "Pour vous" opens after the tab slide; tapping "Mes plongeons" again meanwhile stays here.
  const tabSwitchRef = useRef(0);
  const selectTab = (tab: PlayerTab) => {
    const attempt = ++tabSwitchRef.current;
    if (tab === "mine") { rememberPlayerTab("mine"); return; }
    if (selected) keepMineClip(selected.id);
    rememberPlayerTab("forYou");
    const state = { tab: "forYou", ...switchedFeedState(location.state) };
    void tabSlide().then(() => { if (attempt === tabSwitchRef.current) navigate("/dives/for-you", { state }); });
  };
  const [lastTab] = useState(lastPlayerTab);
  const [mineEntry, setMineEntry] = useState<number | null>(null);
  useEffect(() => {
    if (lastTab === "mine" && user) void mineClip().then(setMineEntry);
  }, [lastTab, user]);
  // Leaving the player (or this page) cancels a pending tab switch.
  useEffect(() => () => { tabSwitchRef.current++; }, []);
  const playerOrigin = (location.state as { from?: string } | null)?.from;
  // A clip reached from outside the Library (and not a deep link) has a page
  // behind it in this tab; closing returns there instead of to the Library.
  const viewerHasOrigin = Boolean(clipParam) && location.state?.libraryViewerOrigin == null && canGoBackInApp(location.state);
  // "Back" whenever closing returns to another page rather than the Library.
  const viewerBackLabel = (playerTabs ? !playerOrigin && playerExitSteps(location.state) : viewerHasOrigin) ? t("common.back") : undefined;
  const closeViewer = () => {
    tabSwitchRef.current++;
    const playerSteps = playerExitSteps(location.state);
    const clean = new URLSearchParams(searchParams);
    clean.delete('clip');
    const libraryUrl = location.pathname + (clean.size ? `?${clean}` : '');
    if (location.state?.libraryViewerOrigin === libraryUrl) navigate(-1);
    // The player's two feeds close to the page that opened them.
    else if (playerTabs && playerOrigin) navigate(playerOrigin, { replace: true });
    else if (playerTabs && playerSteps) navigate(-playerSteps);
    // Opened from another page (a profile, a message, Activity…): back to it.
    else if (!playerTabs && viewerHasOrigin) navigate(-1);
    else update({ clip: null }, { state: { ...location.state, libraryViewerOrigin: undefined } });
  };

  const visible = filtered.slice(0, shown);
  const facetScopeParams = useMemo(() => {
    const { height: _height, ...rest } = pageParams;
    return rest;
  }, [pageParams]);
  const facetParamsKey = JSON.stringify(facetScopeParams);
  const [heightFacets, setHeightFacets] = useState<{ key: string; heights: string[]; partial?: boolean } | null>(null);
  const facetScopeParamsRef = useRef(facetScopeParams);
  facetScopeParamsRef.current = facetScopeParams;
  useEffect(() => {
    let active = true;
    // C1 (profil 12): the Height select derives from the authorized scope as
    // a whole (every other filter, never the height it filters), so the same
    // URL answers the same options and switching the dimension needs no
    // detour through All heights. Failures fall back to the row-derived list.
    // The facet answer is EXPLICITLY bounded (limit + partial + after): the
    // client follows the keyset until the server says the domain is
    // complete; if a safety cap (MAX_FACET_PAGES) is ever reached while the
    // server still reports `partial`, the PARTIAL state stays visible
    // instead of presenting the walk as the whole domain.
    const facets: string[] = [];
    const MAX_FACET_PAGES = 10;
    const walk = (after: string, depth: number): Promise<void> => api
      .get('/api/v1/dives/library/facets', { params: { ...facetScopeParamsRef.current, ...(after ? { after } : {}) } })
      .then((response) => {
        if (!active || !Array.isArray(response.data?.heights)) return;
        facets.push(...response.data.heights);
        const stillPartial = Boolean(response.data.partial && response.data.after);
        // The server's partial flag is stored AS OF EVERY PAGE: while the
        // walk keeps following continuations — and if one of them fails —
        // a capped list is never stored or displayed as the whole domain.
        setHeightFacets({
          key: facetParamsKey,
          heights: [...new Set(facets)],
          partial: stillPartial,
        });
        if (stillPartial && depth + 1 < MAX_FACET_PAGES) return walk(response.data.after, depth + 1);
      })
      .catch(() => {
        // A failed continuation only ever follows a page that announced
        // `partial`: re-assert it so a failure can never downgrade the
        // visible options to a false-complete list (finding a49b53ad).
        if (!active || facets.length === 0) return;
        setHeightFacets(previous => (
          previous && previous.key === facetParamsKey ? { ...previous, partial: true } : previous
        ));
      });
    void walk('', 0);
    return () => { active = false; };
  }, [facetParamsKey, reloadKey, accessKey]);
  const heights = useMemo(
    () => {
      const fromRows = [...new Set(dives
        .filter(dive => !dive.is_lineup && (!sessionId || dive.session_id === sessionId))
        .map(dive => dive.height))].sort(
        (a, b) => Number(a) - Number(b),
      );
      // Full-scope heights stay in the list even while one height is active;
      // a page slice can no longer prune its own answer (profil 12 C1).
      const options = heightFacets && heightFacets.key === facetParamsKey
        ? [...heightFacets.heights, ...fromRows.filter((height) => !heightFacets.heights.includes(height))]
        : fromRows;
      if (heightFilter && !options.includes(heightFilter)) options.push(heightFilter);
      return options.sort((a, b) => Number(a) - Number(b));
    },
    [dives, heightFacets, facetParamsKey, heightFilter, sessionId],
  );
  const activeFilters = [
    heightFilter,
    contextFilter,
    performanceFilter,
    ...modifiers,
    deferredQuery,
    period,
    sessionId ? "" : contentType,
  ].filter(Boolean).length;
  // Full recordings have no dive code, height or performance metadata.
  // They belong in the browsing timeline, but cannot match a dive search:
  // any text query or dive-specific filter hides them, while the period
  // window still applies to the sessions shown while browsing. The dives-only
  // content type hides them too; asking for sessions only never resurrects
  // them under a dive-specific filter (they cannot match it).
  const sessionsHiddenBySearch = Boolean(
    sessionId || query.trim() || heightFilter || contextFilter || performanceFilter || modifiers.length,
  );
  const visibleSessions = useMemo(() => {
    if (sessionsHiddenBySearch || contentType === "dives") return [];
    return sharedSessions.filter(session => !periodFrom || session.date >= periodFrom.slice(0, 10));
  }, [sharedSessions, sessionsHiddenBySearch, periodFrom, contentType]);
  // Nothing left to reveal or fetch for the current content type: say so,
  // so a last "load more" that brought nothing visible is not a dead click.
  const sessionsExhausted = contentType === "dives" || sessionsHiddenBySearch || !user?.features?.shared_sessions
    || (sessionsKnown && !sessionsCursor);
  const divesExhausted = contentType === "sessions" || (!nextCursor && shown >= filtered.length);
  const libraryExhausted = !loading && !aggregated && sessionsExhausted && divesExhausted
    && (filtered.length > 0 || visibleSessions.length > 0);
  const reset = () =>
    update({
      q: null,
      height: null,
      context: null,
      performance: null,
      modifiers: null,
      period: null,
      content: null,
    });

  return (
    <div className="mx-auto max-w-[1440px] pb-10">
      <header className="library-heading workspace-heading items-center gap-x-2 gap-y-3 border-b border-app pb-3 sm:pb-4">
        <h1 className="min-w-0 text-[30px] font-semibold leading-tight tracking-tight text-app-text sm:text-[32px]">
          {t("nav.dives")}
        </h1>
        <MobileShellActions />
        <div className="library-mobile-views flex gap-1 rounded-xl border border-app bg-app-panel p-1 sm:hidden">
          {(
            [
              ["grid", t("dives.viewClips")],
              ["codes", t("dives.viewByCode")],
              ["progress", t("codeAnalysis.progressTab")],
            ] as const
          ).map(([value, label]) => {
            // Selected state derives from the view param itself: a `!aggregated`
            // shortcut would mark Clips active for the other views too.
            const pressed = value === "grid" ? (view ?? "grid") === "grid" : view === value;
            return (
              <button
                key={value}
                type="button"
                onClick={() => {
                  update({ view: value === "grid" ? null : value });
                }}
                aria-pressed={pressed}
                className={`min-h-[44px] flex-1 rounded-lg px-3 text-sm font-medium transition-colors ${pressed ? "bg-app-panel-elevated text-app-accent" : "text-app-muted hover:text-app-text"}`}
              >
                {label}
              </button>
            );
          })}
        </div>
        <button
          type="button"
          aria-label={t("dives.refresh")}
          title={t("dives.refresh")}
          disabled={loading}
          onClick={() => { clearLibraryCache(); setReloadKey(key => key + 1); }}
          className="library-refresh touch-target inline-flex shrink-0 items-center justify-center rounded-xl border border-app bg-app-panel text-app-muted transition-colors hover:border-app-strong hover:text-app-text disabled:opacity-50"
        >
          <RefreshCw className="h-4 w-4" />
        </button>
        {user && (
          <Link
            // The player opens on the feed used last on this device.
            to={mineEntry ? mineClipUrl(mineEntry) : "/dives/for-you"}
            state={{ from: `${location.pathname}${location.search}`, ...(mineEntry ? MINE_STATE : {}) }}
            className="library-for-you touch-target"
          >
            <span className="library-for-you-icon" aria-hidden="true"><Sparkles className="h-4 w-4" /></span>
            <span className="library-for-you-text">
              <span className="library-for-you-label">{t("forYou.title")}</span>
              <span className="library-for-you-hint">{t("forYou.entryHint")}</span>
            </span>
            <ChevronRight className="library-for-you-chevron h-4 w-4" aria-hidden="true" />
          </Link>
        )}
        <TriageHeaderButton />
        <AddVideos onAdded={() => { clearLibraryCache(); setReloadKey(key => key + 1); }} />
      </header>
      <PendingBanner />
      <PhotosAutosaveBanner />
      <GettingStarted />
      {sessionId && <div className="mt-3 flex items-center justify-between gap-2 rounded-xl border border-app bg-app-panel px-3 text-sm">
        {validDate(day) && user?.features?.calendar
          ? <Link className="inline-flex min-h-11 items-center gap-2 text-app-accent" state={{ revealDay: true }} to={calendarDayUrl(day, location.state)}>
              <CalendarDays size={17} aria-hidden />{selectionLabel} · {format(parseISO(day), "d MMM yyyy", { locale: appLocale() })}
            </Link>
          : <span>{selectionLabel}</span>}
        <button type="button" className="inline-flex min-h-11 items-center gap-2" onClick={() => update({ session: null, day: null, dayOnly: null })}>
          {calendar.t.allShort}<X size={16} aria-hidden />
        </button>
      </div>}
      <section className="library-tools mt-4 space-y-2.5" aria-label={t("dives.filtersAria")}>
        <div className="flex flex-wrap items-center gap-2 sm:grid sm:grid-cols-[auto_minmax(0,1fr)_auto]">
          <div className={`${filtersOpen ? "flex" : "hidden"} order-last w-full gap-1 rounded-xl border border-app bg-app-panel p-1 sm:order-none sm:flex sm:h-11 sm:w-auto sm:shrink-0`}>
            {(
              [
                ["self", t("dives.myDives")],
                ["all", t("dives.community")],
              ] as const
            ).map(([value, label]) => (
              <button
                key={value}
                type="button"
                onClick={() => {
                  update({ scope: value });
                }}
                aria-pressed={scope === value}
                className={`min-h-[44px] flex-1 whitespace-nowrap rounded-lg px-3 text-sm font-medium transition-colors sm:min-h-0 ${scope === value ? "bg-app-panel-elevated text-app-accent" : "text-app-muted hover:text-app-text"}`}
              >
                {label}
              </button>
            ))}
          </div>
          <label className="relative block min-w-0 flex-1">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-app-muted" />
            <input
              value={query}
              onChange={(event) => update({ q: event.target.value })}
              className="app-input h-11 w-full !pl-10 pr-4 text-sm"
              placeholder={t("dives.searchPlaceholder")}
              aria-label={t("dives.searchAria")}
              data-dives-search
            />
          </label>
          <button
            type="button"
            onClick={() => setFiltersOpen((open) => !open)}
            aria-expanded={filtersOpen}
            aria-controls="library-filters-panel"
            className={`touch-target relative inline-flex items-center justify-center rounded-xl border sm:hidden ${filtersOpen ? "border-app-accent text-app-accent" : "border-app text-app-muted"}`}
            aria-label={t("dives.filters")}
          >
            <SlidersHorizontal className="h-4 w-4" />
            {activeFilters - (deferredQuery ? 1 : 0) + (scope !== "self" ? 1 : 0) > 0 && (
              <span className="absolute -right-1 -top-1 flex h-4 min-w-4 items-center justify-center rounded-full bg-app-accent px-1 text-[10px] font-semibold text-black">
                {activeFilters - (deferredQuery ? 1 : 0) + (scope !== "self" ? 1 : 0)}
              </span>
            )}
          </button>
          <div className="hidden h-11 gap-1 rounded-xl border border-app bg-app-panel p-1 sm:flex">
            {([
              ["grid", "dives.gridView", LayoutGrid],
              ["list", "dives.listView", List],
              ["codes", "dives.codeView", Hash],
              ["progress", "codeAnalysis.progressTab", TrendingUp],
            ] as const).map(([value, label, Icon]) => (
              <button
                key={value}
                type="button"
                onClick={() => {
                  update({ view: value });
                }}
                className={`inline-flex w-9 items-center justify-center rounded-lg transition-colors ${view === value ? "bg-app-panel-elevated text-app-accent" : "text-app-muted hover:bg-[var(--app-hover)] hover:text-app-text"}`}
                aria-label={t(label)}
                title={t(label)}
                aria-pressed={(view ?? "grid") === value}
              >
                <Icon className="h-4 w-4" aria-hidden />
              </button>
            ))}
          </div>
        </div>
        <div id="library-filters-panel" className={`${filtersOpen ? "grid" : "hidden"} library-filters items-center gap-2 sm:grid`}>
          <select
            aria-label={t("dives.heightFilter")}
            value={heightFilter}
            onChange={(event) => update({ height: event.target.value })}
            className="app-input h-11 min-w-0 w-full truncate py-0 text-sm"
          >
            <option value="">{t("dives.allHeights")}</option>
            {heights.map((height) => (
              <option key={height} value={height}>
                {height}
              </option>
            ))}
          </select>
          <select
            aria-label={t("dives.contextFilter")}
            value={contextFilter}
            onChange={(event) => update({ context: event.target.value })}
            className="app-input h-11 min-w-0 w-full truncate py-0 text-sm"
          >
            <option value="">{t("dives.contextAll")}</option>
            <option value="individual">{t("dives.contextIndividual")}</option>
            <option value="sync">{t("dives.contextSync")}</option>
          </select>
          <select
            aria-label={t("dives.ratingFilter")}
            value={performanceFilter}
            onChange={(event) => update({ performance: event.target.value })}
            className="app-input h-11 min-w-0 w-full truncate py-0 text-sm"
          >
            <option value="">{t("dives.allRatings")}</option>
            {PERFORMANCE.map((item) => (
              <option key={item} value={item}>
                {item} · {performanceLabel(item)}
              </option>
            ))}
          </select>
          <select
            aria-label={t("libraryUX.periodFilter")}
            value={period}
            onChange={(event) => update({ period: event.target.value || null })}
            className="app-input h-11 min-w-0 w-full truncate py-0 text-sm"
          >
            <option value="">{t("libraryUX.periodAll")}</option>
            {PERIODS.map(([key]) => (
              <option key={key} value={key}>
                {t(`libraryUX.period${key}`)}
              </option>
            ))}
          </select>
          <select
            aria-label={t("libraryUX.contentTypeFilter")}
            value={contentType}
            onChange={(event) => update({ content: event.target.value || null })}
            disabled={aggregated || !!sessionId}
            title={aggregated ? t("libraryUX.contentTypeAggregated") : undefined}
            className={`app-input library-type-filter h-11 min-w-0 w-full truncate py-0 text-sm${aggregated || sessionId ? " opacity-50" : ""}`}
          >
            <option value="">{t("libraryUX.contentTypeAll")}</option>
            <option value="sessions">{t("libraryUX.contentTypeSessions")}</option>
            <option value="dives">{t("libraryUX.contentTypeDives")}</option>
          </select>
          <div className="library-modifiers relative flex items-center gap-2 sm:justify-self-start">
            <div role="group" aria-label={t("dives.modifiers")} className="flex flex-1 gap-1 rounded-xl border border-app bg-app-panel p-1 sm:h-11">
              {MODIFIERS.map((modifier) => (
                <button
                  key={modifier}
                  type="button"
                  onClick={() =>
                    update({
                      modifiers: modifiers.includes(modifier)
                        ? modifiers
                            .filter((item) => item !== modifier)
                            .join(",") || null
                        : [...modifiers, modifier].join(","),
                    })
                  }
                  aria-pressed={modifiers.includes(modifier)}
                  title={`${modifier} · ${t(`dives.modifierNames.${modifier}`)} — ${t(`dives.modifierDescriptions.${modifier}`)}`}
                  className={`min-h-[44px] min-w-9 flex-1 rounded-lg px-2 text-xs font-medium transition-colors sm:min-h-0 ${modifiers.includes(modifier) ? "bg-app-panel-elevated text-app-accent" : "text-app-muted hover:text-app-text"}`}
                >
                  {modifier}
                </button>
              ))}
            </div>
            <details>
              <summary aria-label={t("dives.modifierHelp")} title={t("dives.modifierHelp")} className="touch-target flex cursor-pointer list-none items-center justify-center rounded-xl border border-app bg-app-panel text-app-muted transition-colors hover:border-app-strong hover:text-app-text focus-visible:outline focus-visible:outline-2 focus-visible:outline-app-accent [&::-webkit-details-marker]:hidden">
                <HelpCircle className="h-4 w-4" aria-hidden="true" />
              </summary>
              <dl className="absolute left-0 top-full z-20 mt-2 w-80 max-w-[calc(100vw-2rem)] space-y-3 border border-app bg-app-panel-elevated p-4 text-sm shadow-lg">
                {MODIFIERS.map(modifier => <div key={modifier}>
                  <dt className="font-semibold text-app-text">{modifier} · {t(`dives.modifierNames.${modifier}`)}</dt>
                  <dd className="mt-1 text-app-muted">{t(`dives.modifierDescriptions.${modifier}`)}</dd>
                </div>)}
                <div>
                  <dt className="font-semibold text-app-text">SYNC · {t("dives.helpSyncName")}</dt>
                  <dd className="mt-1 text-app-muted">{t("dives.helpSyncDescription")}</dd>
                </div>
                <div>
                  <dt className="font-semibold text-app-text">DD · {t("dives.helpDdName")}</dt>
                  <dd className="mt-1 text-app-muted">{t("dives.helpDdDescription")}</dd>
                </div>
                <div>
                  <dt className="font-semibold text-app-text">{t("dives.ratingsItem")} (P/G/M/B/F)</dt>
                  <dd className="mt-1 text-app-muted">{t("dives.ratingsScale")}</dd>
                </div>
              </dl>
            </details>
          </div>
          {heightFacets?.partial && heightFacets.key === facetParamsKey && (
            <span className="col-span-full text-xs text-app-muted" title={t("dives.heightsPartialAria")}>
              {t("dives.heightsPartial")}
            </span>
          )}
          <button
            type="button"
            onClick={reset}
            disabled={!activeFilters}
            className="touch-target col-span-full inline-flex items-center justify-center gap-2 justify-self-start px-2 text-sm text-app-muted hover:text-app-text disabled:hidden sm:justify-self-end"
          >
            <SlidersHorizontal className="h-4 w-4" />
            {t("dives.resetFilters")}
          </button>
        </div>
      </section>
      {loading && <PageLoading />}
      {error && (
        <div
          className="mt-6 border border-red-300/40 bg-red-300/10 p-4 text-sm text-red-100"
          role="alert"
        >
          <p>{error}</p>
          <button
            type="button"
            onClick={() => { clearLibraryCache(); setReloadKey((key) => key + 1); }}
            className="touch-target mt-3 inline-flex items-center gap-2 border border-red-300/50 bg-black/30 px-3 text-sm text-red-50"
          >
            {t("common.retry")}
          </button>
        </div>
      )}
      {!loading && (!error || dives.length > 0) && (
        <section className="mt-3 border-t border-app pt-3 sm:mt-5 sm:pt-5">
          {filtered.length === 0 && !visibleSessions.length ? (
            <div className="border-b border-app py-16 text-center" role="status">
              <p className="font-medium text-app-text">
                {t("dives.noMatches")}
              </p>
              {(activeFilters > 0) && (
                <button
                  type="button"
                  onClick={reset}
                  className="touch-target mt-4 inline-flex items-center gap-2 border border-app-accent bg-app-panel px-4 text-sm text-app-accent"
                >
                  <SlidersHorizontal className="h-4 w-4" />
                  {t("dives.clearFilters")}
                </button>
              )}
            </div>
          ) : (
            aggregated ? (
              codeSummaries ? (
                view === "codes" ? (
                  <CodeCards codes={codeSummaries.codes} sort={codeSort} onSort={(sort) => update({ sort: sort === "recent" ? null : sort })} onOpenClip={openClipId} />
                ) : (
                  <ProgressHub data={codeSummaries} />
                )
              ) : codeSummaryError ? (
                <div className="border border-red-300/40 bg-red-300/10 p-4 text-sm text-red-100" role="alert">{t("dives.errorLoad")}</div>
              ) : (
                <PageLoading />
              )
            ) : (
              <>
                {view === "grid" ? (
                  <LibraryCardGrid calendar={user?.features?.calendar && !sessionId} sessions={visibleSessions} attempts={visible} onOpen={openClip} showDiver={scope === "all"} />
                ) : (
                  <div className="border border-app bg-app-panel">
                    {mergeSessionsAndDives(visibleSessions, visible).map((entry) => (
                      entry.kind === "session" ? (
                        <SessionRow key={`session-${entry.session.session_id}`} session={entry.session} />
                      ) : (
                        <AttemptRow
                          key={entry.dive.id}
                          dive={entry.dive}
                          showDiver={scope === "all"}
                          onOpen={() => openClip(entry.dive)}
                        />
                      )
                    ))}
                  </div>
                )}
                {shown < filtered.length && (
                  <div className="mt-5 text-center">
                    <button
                      type="button"
                      onClick={() => setShown((count) => count + 48)}
                      className="touch-target border border-app bg-app-panel px-5 text-sm text-app-text"
                    >
                      {t("libraryUX.showMoreAttempts", {
                        count: Math.min(48, filtered.length - shown),
                      })}
                    </button>
                  </div>
                )}
              </>
            )
          )}
        </section>
      )}
      {sessionsCursor && !sessionsHiddenBySearch && contentType !== "dives" && (
        <div className="mt-5 text-center">
          <button
            type="button"
            className="touch-target border border-app bg-app-panel px-5 text-sm text-app-text"
            onClick={async () => {
              const d = await trainingSessions(sessionsCursor);
              setSharedSessions((s) => [...s, ...d.items]);
              setSessionsCursor(d.next_cursor);
            }}
          >
            {t("libraryUX.loadMoreSessions")}
          </button>
        </div>
      )}
      {!loading && nextCursor && !aggregated && contentType !== "sessions" && shown >= filtered.length && (
        <div className="mt-5 text-center">
          <button type="button" disabled={loadingMore || resumeWalkingRef.current} onClick={() => void loadMore()}
            className="touch-target border border-app bg-app-panel px-5 text-sm text-app-text disabled:opacity-50">
            {loadingMore ? t('common.loading') : t('dives.loadMore')}
          </button>
        </div>
      )}
      {libraryExhausted && (
        <p className="mt-5 text-center text-sm text-app-muted" role="status">
          {t(contentType === "sessions" ? "libraryUX.endSessions" : contentType === "dives" ? "libraryUX.endDives" : "libraryUX.endAll")}
        </p>
      )}
      {/* "Mes plongeons" from the player: keep the player's frame up while the
          clip resolves, instead of flashing the library behind it. */}
      {playerTabs && !selected && clipParam && !error && resolvedClip !== clipParam && (
        <PlayerShell active="mine" onSelect={selectTab} onClose={closeViewer} backLabel={viewerBackLabel} />
      )}
      {selected && (
        <Suspense fallback={playerTabs ? <PlayerShell active="mine" onSelect={selectTab} onClose={closeViewer} backLabel={viewerBackLabel} /> : <PageLoading message={t("dives.openingVideo")} />}>
          <ClipViewer
          attempt={selected}
          attempts={filtered}
          onClose={closeViewer}
          onMove={moveToClip}
          playbackRate={playbackRate}
          onPlaybackRateChange={setPlaybackRate}
          onUpdate={updated => { clearLibraryCache(); setDives(current => current.map(dive => dive.id === updated.id ? updated as Dive : dive)); }}
          onDelete={() => { clearLibraryCache(); setDives(current => current.filter(dive => dive.id !== selected.id)); closeViewer(); }}
          feedTabs={playerTabs ? { active: "mine", onSelect: selectTab } : undefined}
          backLabel={viewerBackLabel}
          />
        </Suspense>
      )}
    </div>
  );
}
