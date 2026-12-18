import { useSheetDrag } from "./useSheetDrag";
import { fmtRate } from '../../utils/formatNumber'
import { scoreNumber } from '../evaluation/scoreFormatting'
import ReactionChips from "./ReactionChips";
import ReactionTray from "./ReactionTray";
import ReactionTicker from "./ReactionTicker";
import ReactionPeople from "./ReactionPeople";
import ClipMoreSheet from "./ClipMoreSheet";
import { format, formatDistanceToNow } from "date-fns";
import { appLocale } from "../../utils/dateLocale";
import MemberAvatar from "../MemberAvatar";
import { REACTION_BY_KIND, REACTIONS, rememberReaction, type ReactionKind } from "./reactionCatalog";
import { preparePlaybackWindow, waitForWarmup } from '../../utils/preparedPlayback'
import { localClipOrder, localCopyPending, localPlaybackKey, subscribeLocalClips, wantLocalClips } from '../../utils/reelsMedia'
import { useTranslation } from 'react-i18next'
import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  ArrowLeft,
  BarChart3,
  ChevronLeft,
  ChevronRight,
  Heart,
  MessageCircle,
  X,
  ChevronUp,
  EyeOff,
  Info,
  Lock,
  Minimize,
  Smile,
  SmilePlus,
  ThumbsUp,
} from "lucide-react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import type { Attempt } from "../../utils/attemptPresentation";
import {
  attemptDate,
  attemptDay,
  ratingPhases,
  modifiersFor,
  performanceLabel,
  platformTypeName,
} from "../../utils/attemptPresentation";
import { diveCodeName } from "../../i18n/diveNames";
import type { UserPlaybackIntent } from "../DiveVideoPlayer";
import { cachedPreview, getPreview } from "../../utils/mediaPreview";
import { warmAdjacentClips } from "../../utils/playbackWarming";
import { useModalOverlay, isTopOverlay } from "../../utils/overlays";
import ImmersiveControls, { type FeedDragEnd } from "./ImmersiveControls";
import DiveVideoPlayer from "../DiveVideoPlayer";
import ClipViewerNavigation, { PLAYBACK_RATES } from "./ClipViewerNavigation";
import ClipFilmstrip from "./ClipFilmstrip";
import ClipEvaluation, { useDiveEvaluation } from "./ClipEvaluation";
import DiveManagement, { DeleteDive } from "./DiveManagement";
import DiveVisibilityControl from "./DiveVisibilityControl";
import FederateDiveControl from "./FederateDiveControl";
import ClipDetails from "./ClipDetails";
import ClipComments from "./ClipComments";
import ShareDiveButton from "./ShareDiveButton";
import DownloadDiveButton from "./DownloadDiveButton";
import { useDiveSocial } from "./useDiveSocial";
import { useNavigationIntent } from "../../hooks/useNavigationIntent";
import { getCodeAttempts } from "../../services/codeSummariesApi";
import { libraryKey } from "../../services/libraryCache";
import { useAuth } from "../../contexts/AuthContext";
import "./clipViewer.css";

/**
 * A recommendation feed playing through the viewer (For You). Everything is
 * optional and per current clip: without it the viewer is unchanged.
 */
export type ClipFeed = {
  /** Shown in the header in place of the position, which a growing feed does not have. */
  title: string;
  /** The current clip's presented video element (see DiveVideoPlayer). */
  onUserSeek?: (video: HTMLVideoElement, target: number, source: number) => void;
  onVideo?: (attemptId: number, video: HTMLVideoElement | null) => void;
  /** A sheet, tray or menu covers the clip: playback behind it is not watching. */
  onCoveredChange?: (covered: boolean) => void;
  /** A positive social action on the clip: like, new reaction, comment. */
  onSocial?: (attemptId: number) => void;
  /** Explicit feedback on the current clip. */
  saving?: boolean;
  more: boolean;
  onMore: () => void;
  onHide: () => void;
  /** Feed state over the video (loading more, end, offline, confirmations). */
  status?: React.ReactNode;
};

const TYPING_TARGET = 'input, textarea, select, [contenteditable="true"]';
const INTERACTIVE_TARGET =
  'input, textarea, select, button, a, video, [contenteditable="true"], [role="slider"], [role="combobox"]';

/** How long the overlay HUD stays up after the last activity before it fades. */
export const HUD_HIDE_DELAY_MS = 1500;
const AUTO_SCROLL_KEY = "clip-auto-scroll";

// Feed-pager navigation (TikTok/Reels-style drag-follow), mobile only.
//
// The live dive stays mounted in the middle while warmed poster frames sit
// above/below it. A vertical drag translates the frames 1:1 with the finger
// (direct DOM writes, zero React renders); release commits (snap) or
// cancels (spring back) based on drag distance or fling velocity. Only one
// video player is ever mounted — neighbors are posters from the shared
// preview cache, whose bytes the existing warming pipeline already
// pre-loads. Desktop and reduced-motion keep the instant swap.
export const FEED_PUSH_DURATION_MS = 240;
export const FEED_SPRING_DURATION_MS = 200;
export const FEED_COMMIT_FRACTION = 0.25;
export const FEED_FLING_VELOCITY_PX_MS = 0.6;
export const FEED_FLING_MIN_PX = 24;
const MOBILE_PAGER_QUERY = "(max-width: 599px)";
// Tablets and desktops: video, filmstrip and a permanent side panel. Phones
// (and phones in landscape) keep the immersive overlay player.
export const STUDIO_QUERY =
  "(min-width: 1024px), (min-width: 600px) and (min-height: 600px)";

type PanelTab = "evaluation" | "comments" | "reactions" | "details";
/** The emoji row Reels puts over the comment field. */
const COMMENT_EMOJIS = ["❤️", "🙌", "🔥", "👏", "😢", "😍", "😮", "😂"] as const;

// Pinch-to-clean-view (Instagram-style). Closing two fingers by this much of
// the starting span takes the view all the way to clean; past it the video
// keeps shrinking a little (rounded, like a card) and springs back on release.
export const PINCH_RANGE = 0.35;
export const PINCH_OVERSHOOT_RANGE = 0.6;
export const PINCH_MAX_SHRINK = 0.12;
export const PINCH_MAX_RADIUS_PX = 28;

/** Where a pinch stands. `progress` is 0 (overlays + cropped fill) to 1
 * (clean, whole frame); `overshoot` is 0..1 once the fingers go past clean. */
export function pinchState(startClean: boolean, ratio: number) {
  if (!Number.isFinite(ratio) || ratio <= 0) {
    return { progress: startClean ? 1 : 0, overshoot: 0, clean: startClean };
  }
  const raw = (startClean ? 1 : 0) + (1 - ratio) / PINCH_RANGE;
  const progress = Math.min(1, Math.max(0, raw));
  const overshoot = Math.min(1, Math.max(0, (raw - 1) / PINCH_OVERSHOOT_RANGE));
  return { progress, overshoot, clean: raw >= 0.5 };
}

export function shouldEnableFeedPager(): boolean {
  try {
    const reduce =
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ??
      false;
    if (reduce) return false;
    // Mobile-only, matching the max-width:599px mobile styles. An unknown
    // viewport (e.g. jsdom) defaults to enabled so tests can observe it.
    return window.matchMedia?.(MOBILE_PAGER_QUERY).matches ?? true;
  } catch {
    return false;
  }
}

/** Release commits when the drag covers a quarter of the stage, or when a
 * fast fling (same sign as the displacement) escapes a short drag. */
export function shouldCommitDrag(
  dy: number,
  height: number,
  velocity: number,
): boolean {
  if (!Number.isFinite(height) || height <= 0) return false;
  if (Math.abs(dy) > height * FEED_COMMIT_FRACTION) return true;
  return (
    Math.abs(velocity) > FEED_FLING_VELOCITY_PX_MS &&
    Math.abs(dy) > FEED_FLING_MIN_PX &&
    Math.sign(velocity) === Math.sign(dy)
  );
}

/**
 * The warmed poster of a neighboring dive, revealed while the finger drags.
 * Poster-only (never a player): focus can never land here, and mounting one
 * costs a single cached image instead of a media-status lookup + decoder.
 */
function ClipNeighborFrame({
  attempt,
  position,
  frameRef,
}: {
  attempt: Attempt;
  position: "prev" | "next";
  frameRef: React.Ref<HTMLDivElement>;
}) {
  const [poster, setPoster] = useState<string | null>(() =>
    attempt.video_uuid
      ? (cachedPreview(attempt.video_uuid)?.posterUrl ?? null)
      : null,
  );
  useEffect(() => {
    if (poster || !attempt.video_uuid) return;
    let live = true;
    void getPreview(attempt.video_uuid).then((preview) => {
      if (live) setPoster(preview.posterUrl);
    });
    return () => {
      live = false;
    };
  }, [attempt.video_uuid, poster]);
  return (
    <div
      ref={frameRef}
      className={`clip-pager-neighbor is-${position}`}
      aria-hidden="true"
      data-neighbor={attempt.id}
    >
      {poster ? <img src={poster} alt="" draggable={false} /> : null}
      <div className="clip-neighbor-shade" />
      <p className="clip-neighbor-label">
        {attempt.dive_code}
        <span>{attemptDate(attempt)}</span>
      </p>
    </div>
  );
}

export default function ClipViewer({
  attempt,
  attempts,
  onClose,
  onMove,
  playbackRate,
  onPlaybackRateChange,
  onUpdate,
  onDelete,
  onAnalyse,
  workflow,
  feed,
  feedTabs,
}: {
  attempt: Attempt;
  attempts: Attempt[];
  onClose: () => void;
  onMove: (attempt: Attempt) => void;
  playbackRate: number;
  onPlaybackRateChange: (rate: number) => void;
  onUpdate?: (attempt: Attempt) => void;
  onDelete?: () => void;
  onAnalyse?: (attempt: Attempt) => void;
  workflow?: { title: string; backLabel: string; content: React.ReactNode; navigationDisabled?: boolean; positionLabel?: string; history?: { sessionLabel?: string; total: number; previous: boolean; next: boolean; loading: boolean; onPrevious: () => void; onNext: () => void } };
  feed?: ClipFeed;
  /** "Pour toi / Mes plongeons" in the header, when this player is one of the two feeds. */
  feedTabs?: { active: "forYou" | "mine"; onSelect: (tab: "forYou" | "mine") => void };
}) {
  const { t, i18n } = useTranslation();
  const navigationBlocked = Boolean(workflow?.navigationDisabled);
  const navigationBlockedRef = useRef(navigationBlocked);
  navigationBlockedRef.current = navigationBlocked;
  const noMediaVideo = useRef<HTMLVideoElement>(null);
  // The player's user-pause latch, fed by THIS keyboard transport: the
  // player fills it while mounted (swapRef-style), the space handler
  // reports every deliberate play/pause through it.
  const userIntentRef = useRef<UserPlaybackIntent | null>(null);
  const index = attempts.findIndex((item) => item.id === attempt.id);
  const total = attempts.length;
  const location = useLocation();
  const [aspectRatio, setAspectRatio] = useState(9 / 16);
  const [studio, setStudio] = useState(
    () => window.matchMedia?.(STUDIO_QUERY).matches ?? true,
  );
  // Phones play clips the Instagram Reels way; triage-style workflows keep
  // their transport row and footer navigation.
  const reels = !studio && !workflow;
  const reelsRef = useRef(reels);
  reelsRef.current = reels;
  useEffect(() => {
    if (!reels) return;
    document.body.classList.add("reels-open");
    return () => document.body.classList.remove("reels-open");
  }, [reels]);
  // The panel tab survives moving between dives; on phones the panel is a
  // sheet opened from the overlay (comments button, description swipe).
  const [tab, setTab] = useState<PanelTab>("evaluation");
  const [sheetOpen, setSheetOpen] = useState(false);
  const detailsOpen = sheetOpen && tab === "details";
  const commentsOpen = sheetOpen && tab === "comments";
  const reactionsOpen = sheetOpen && tab === "reactions";
  // The quick reaction tray (phones), opened from the rail over the video.
  const [trayOpen, setTrayOpen] = useState(false);
  const [burst, setBurst] = useState<{ id: number; emoji: string } | null>(null);
  // Reels layout: the caption expands in place; the "more" sheet holds the rest.
  // Tapping the caption opens it whole above the comments (Instagram's caption sheet).
  const [captionSheet, setCaptionSheet] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  const [qualitySlot, setQualitySlot] = useState<HTMLElement | null>(null);
  const [sheetMuteSlot, setSheetMuteSlot] = useState<HTMLElement | null>(null);
  const moreButtonRef = useRef<HTMLButtonElement>(null);
  const reactButtonRef = useRef<HTMLButtonElement>(null);
  const [shareOpen, setShareOpen] = useState(false);
  // Auto-scroll (Reels "Défilement auto"): the next dive starts when one ends.
  const [autoScroll, setAutoScrollState] = useState(() => {
    try { return localStorage.getItem(AUTO_SCROLL_KEY) === "1"; } catch { return false; }
  });
  const setAutoScroll = (on: boolean) => {
    setAutoScrollState(on);
    try { localStorage.setItem(AUTO_SCROLL_KEY, on ? "1" : "0"); } catch { /* private mode */ }
  };
  // Reels sheets follow the finger from their top edge: down closes (or
  // leaves full height), up opens to full height, as on Instagram.
  const [sheetExpanded, setSheetExpanded] = useState(false);
  const sheetDragHandlers = useSheetDrag({
    onClose: () => closePanel(),
    expanded: sheetExpanded,
    onExpandedChange: setSheetExpanded,
    heights: { rest: 60, expanded: 92 },
  });
  // Focus goes back to whatever opened the sheet (Safari never focuses a
  // tapped button, so openers are passed in rather than read from focus).
  const sheetOpener = useRef<HTMLElement | null>(null);
  const captionTextRef = useRef<HTMLButtonElement>(null);
  const authorRef = useRef<HTMLDivElement>(null);
  const routerNavigate = useNavigate();
  /** The author block stays transparent to touches, so a swipe starting on
   * it still pages; the video layer hands single taps here. The picture or
   * name opens the diver's profile when they have an account. Otherwise,
   * and on the dive line (cut with "…" when long), the tap opens the whole
   * caption, like the line under them. Keyboard users have the name link
   * and that line's button. */
  const tapOnAuthor = (x: number, y: number) => {
    // A cleared or fading caption (hold, clean view, hidden HUD) is not a target.
    const caption = authorRef.current?.closest<HTMLElement>(".clip-caption");
    const look = caption ? getComputedStyle(caption) : null;
    if (!look || look.visibility === "hidden" || Number(look.opacity || 1) < 0.5) return false;
    const under = (part: Element | null | undefined) => {
      const box = part?.getBoundingClientRect();
      return !!box && box.width > 0 && x >= box.left && x <= box.right && y >= box.top && y <= box.bottom;
    };
    const author = authorRef.current;
    if (!author) return false;
    // Each picture and name of a synchro pair opens its own diver's profile.
    const person = [...author.querySelectorAll<HTMLElement>("[data-profile]")].find(under);
    if (person) {
      routerNavigate(`/users/${person.dataset.profile}`);
      return true;
    }
    if (![...author.children].some(under)) return false;
    openCaptionSheet(captionTextRef.current);
    return true;
  };
  const openSheet = (next: PanelTab, opener?: HTMLElement | null) => {
    if (opener) sheetOpener.current = opener;
    setTab(next);
    setCaptionSheet(false);
    setSheetOpen(true);
  };
  const openCaptionSheet = (opener?: HTMLElement | null) => {
    if (opener) sheetOpener.current = opener;
    setTab("comments");
    setCaptionSheet(true);
    setSheetOpen(true);
  };
  // Pinch-in on the video: overlays hide and the whole frame shows, like
  // Instagram. Per-dive: moving to another clip restores the overlays.
  const [cleanView, setCleanView] = useState(false);
  const [pinching, setPinching] = useState(false);
  const [pinchEnds, setPinchEnds] = useState(0);

  // Auto-hiding HUD (TikTok-style): the overlay cluster — header gradient,
  // shade, action rail, caption, transport and footer navigation — shows,
  // then fades after HUD_HIDE_DELAY_MS without pointer or keyboard activity.
  // The hide removes the gradients WITH the elements, so nothing is left
  // ghosting over the video. Three inputs drive it: any activity re-arms the
  // hide timer (revealed by taps, mouse movement and keys anywhere in the
  // viewer), a paused clip holds the HUD up without any timer, and a
  // sustained press on the video (the 2× hold) dismisses it while the finger
  // is down even on a paused clip, revealing again on release.
  const [hudShown, setHudShown] = useState(true);
  const [hudPressed, setHudPressed] = useState(false);
  const hudVisible = hudShown && !hudPressed;
  const hudPausedRef = useRef(false);
  const hudPressedRef = useRef(false);
  const hudTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const clearHudTimer = () => {
    if (hudTimerRef.current !== null) {
      clearTimeout(hudTimerRef.current);
      hudTimerRef.current = null;
    }
  };
  // One activity handler for the whole viewer: any pointer inside it — video
  // taps and swipes, transport scrubs, caption and rail taps, mouse movement
  // — shows the overlays and restarts the countdown.
  const revealHud = useCallback(() => {
    if (hudPressedRef.current) return;
    setHudShown(true);
    // Reels overlays never fade on their own (only a hold clears them).
    if (reelsRef.current) {
      clearHudTimer();
      return;
    }
    if (hudPausedRef.current) {
      clearHudTimer();
      return;
    }
    clearHudTimer();
    hudTimerRef.current = setTimeout(() => {
      hudTimerRef.current = null;
      if (hudPausedRef.current) return;
      setHudShown(false);
    }, HUD_HIDE_DELAY_MS);
  }, []);
  // ImmersiveControls announces every real paused-state change (and the
  // element's initial one): paused keeps the HUD up until playback resumes.
  const onHudPausedChange = useCallback(
    (paused: boolean) => {
      hudPausedRef.current = paused;
      if (paused) {
        clearHudTimer();
        setHudShown(true);
      } else {
        revealHud();
      }
    },
    [revealHud],
  );
  // Presses arrive from the hold itself: while the finger holds, the HUD
  // stays dismissed no matter what moves over the surface.
  const onHudPressChange = useCallback(
    (pressing: boolean) => {
      hudPressedRef.current = pressing;
      setHudPressed(pressing);
      if (!pressing) revealHud();
    },
    [revealHud],
  );
  useEffect(() => () => clearHudTimer(), []);

  // The stage video as sized on mobile: its contain-fit picture box, and the
  // zoom that makes it fill the stage the way `cover` would.
  const [picture, setPicture] = useState({ width: 0, height: 0, cover: 1 });
  const {
    social,
    setSocial,
    like,
    react,
    say,
    refresh: refreshSocial,
    error: socialError,
    busy: socialBusy,
    retry,
  } = useDiveSocial(attempt.id, undefined, feed?.onSocial);
  const { user } = useAuth();
  const feedRef = useRef(feed);
  feedRef.current = feed;
  const noteSocial = () => feedRef.current?.onSocial?.(attempt.id);
  const evaluation = useDiveEvaluation(attempt.id, Boolean(user));
  const panelTab: PanelTab = !user && tab === "evaluation" ? "details" : tab;
  // Hover/pointer-down on the Analysis action speculatively prepares the
  // analysis result so the destination page meets ready data instead of
  // opening on a compute round-trip. Consume-once: the page's own call
  // takes over; retries fall back to its normal fetch.
  const analysisIntent = useNavigationIntent(
    `/dives/analysis/${attempt.dive_code}?attempt=${attempt.id}`,
    () => {
      void getCodeAttempts(attempt.dive_code, user?.divers?.length ? 'self' : 'all', libraryKey(user)).catch(() => undefined);
      return Promise.resolve();
    },
  );
  const viewportRef = useRef<HTMLDivElement>(null);
  const currentRef = useRef<HTMLDivElement>(null);
  const prevFrameRef = useRef<HTMLDivElement>(null);
  const nextFrameRef = useRef<HTMLDivElement>(null);
  // A commit/snap animation in flight: drag input is ignored until it lands.
  const animatingRef = useRef(false);
  const commitTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Stage height captured once per gesture so moves never force layout.
  const dragHeightRef = useRef<number | null>(null);
  // The selection the live frame shows. Lags the `attempt` prop during a
  // commit snap; external changes (Back button, filters) adopt instantly.
  const displayedIdRef = useRef(attempt.id);
  // Previous index inside the viewer, the swipe sign that steers the
  // rolling warm window. null until the first adopt-effect runs.
  const warmedIndexRef = useRef<number | null>(null);
  const [pagerEnabled, setPagerEnabled] = useState(shouldEnableFeedPager);
  const prevAttempt = index > 0 ? attempts[index - 1] : null;
  const nextAttempt = index < total - 1 ? attempts[index + 1] : null;
  const panelOpen = sheetOpen;
  const panelRef = useRef<HTMLElement>(null);
  const commentsButtonRef = useRef<HTMLButtonElement>(null);
  const scrimRef = useRef<HTMLButtonElement>(null);
  const closePanel = () => {
    setSheetOpen(false);
    setSheetExpanded(false);
    // Over the video again: show the HUD and arm its countdown.
    revealHud();
  };
  const setFrameTransform = (el: HTMLDivElement | null, y: number | null) => {
    if (!el) return;
    el.style.transform = y === null ? "" : `translateY(${y}px)`;
  };
  // Running WAAPI frame animations. Clearing an inline transform does NOT
  // stop them (they composite independently), so every reset path must
  // cancel them explicitly — otherwise a retained frame keeps sliding over
  // the newly selected dive.
  const frameAnimsRef = useRef<Animation[]>([]);
  const trackFrameAnimation = (anim: unknown) => {
    if (
      !anim ||
      typeof (anim as Animation).cancel !== "function"
    )
      return;
    const animation = anim as Animation;
    frameAnimsRef.current.push(animation);
    const drop = () => {
      frameAnimsRef.current = frameAnimsRef.current.filter(
        (item) => item !== animation,
      );
    };
    try {
      animation.finished?.then(drop, drop);
    } catch {
      // Engines without `finished`: the list drains on the next cancel.
    }
  };
  const cancelFrameAnimations = () => {
    const running = frameAnimsRef.current;
    frameAnimsRef.current = [];
    running.forEach((animation) => {
      try {
        animation.cancel();
      } catch {
        // Already finished between tracking and cancel.
      }
    });
  };
  const animateFrame = (
    el: HTMLDivElement | null,
    keyframes: Keyframe[],
    options: KeyframeAnimationOptions,
  ) => {
    if (!el || typeof el.animate !== "function") return false;
    try {
      trackFrameAnimation(el.animate(keyframes, options));
      return true;
    } catch {
      return false;
    }
  };
  const measureStage = () =>
    viewportRef.current?.clientHeight || window.innerHeight || 0;
  const clearCommitTimer = () => {
    if (commitTimer.current !== null) {
      clearTimeout(commitTimer.current);
      commitTimer.current = null;
    }
  };
  const neighborFrame = (direction: -1 | 1) =>
    direction === 1 ? nextFrameRef.current : prevFrameRef.current;
  const neighborAttempt = (direction: -1 | 1) =>
    direction === 1 ? nextAttempt : prevAttempt;
  /** What the finger actually rendered: full travel, or rubber-banded past
   * a result-set edge where there is nothing to reveal. */
  const renderedDisplacement = (dy: number) => {
    const direction: -1 | 1 = dy < 0 ? 1 : -1;
    return neighborAttempt(direction) ? dy : dy * 0.35;
  };
  // Latest list for revalidating a pending commit: filters/refreshes may
  // replace `attempts` while keeping the selected dive.
  const attemptsRef = useRef(attempts);
  attemptsRef.current = attempts;
  const pendingCommitRef = useRef<{
    targetId: number;
    direction: -1 | 1;
    fromId: number;
  } | null>(null);

  /** Finger-following: translate the live frame and the incoming neighbor
   * 1:1 with the pointer. Direct DOM writes only — no React renders, so the
   * gesture stays at pointer-event rate even on low-end phones. */
  const applyDrag = (dy: number) => {
    if (navigationBlockedRef.current || animatingRef.current || !pagerEnabled) return;
    if (dragHeightRef.current === null) {
      dragHeightRef.current = measureStage();
      viewportRef.current?.classList.add("is-dragging");
    }
    const height = dragHeightRef.current || 0;
    const direction: -1 | 1 = dy < 0 ? 1 : -1;
    const neighbor = neighborAttempt(direction);
    const effective = renderedDisplacement(dy);
    setFrameTransform(currentRef.current, effective);
    if (neighbor && height > 0) {
      setFrameTransform(
        neighborFrame(direction),
        direction * height + effective,
      );
    }
    // The finger may reverse mid-gesture; park the idle side back at base.
    setFrameTransform(neighborFrame(direction === 1 ? -1 : 1), null);
  };

  /** Release: snap through to the neighbor or spring back home. */
  const endDrag = (result: FeedDragEnd) => {
    viewportRef.current?.classList.remove("is-dragging");
    const height = dragHeightRef.current ?? measureStage();
    dragHeightRef.current = null;
    if (animatingRef.current) return;
    const { dy, velocity, cancelled } = result;
    const direction: -1 | 1 = dy < 0 ? 1 : -1;
    const neighbor = neighborAttempt(direction);
    // Animate from the rendered position (rubber-banded at an edge), while
    // the commit decision stays on raw finger travel.
    const rendered = renderedDisplacement(dy);
    if (!cancelled && neighbor && shouldCommitDrag(dy, height, velocity)) {
      commitPush(direction, rendered);
    } else {
      springBack(direction, rendered);
    }
  };

  const springBack = (direction: -1 | 1, fromDy: number) => {
    const current = currentRef.current;
    const frame = neighborFrame(direction);
    const height = measureStage();
    if (!pagerEnabled || !current || typeof current.animate !== "function") {
      setFrameTransform(current, null);
      setFrameTransform(frame, null);
      return;
    }
    animatingRef.current = true;
    cancelFrameAnimations();
    animateFrame(
      current,
      [{ transform: `translateY(${fromDy}px)` }, { transform: "translateY(0)" }],
      { duration: FEED_SPRING_DURATION_MS, easing: "ease-out" },
    );
    if (frame) {
      animateFrame(
        frame,
        [
          { transform: `translateY(${direction * height + fromDy}px)` },
          { transform: `translateY(${direction * height}px)` },
        ],
        { duration: FEED_SPRING_DURATION_MS, easing: "ease-out" },
      );
    }
    clearCommitTimer();
    commitTimer.current = setTimeout(() => {
      commitTimer.current = null;
      animatingRef.current = false;
      cancelFrameAnimations();
      setFrameTransform(currentRef.current, null);
      setFrameTransform(prevFrameRef.current, null);
      setFrameTransform(nextFrameRef.current, null);
    }, FEED_SPRING_DURATION_MS);
  };

  /** Snap through to the neighbor, then swap the selection once it lands. */
  const commitPush = (direction: -1 | 1, fromDy: number) => {
    if (navigationBlockedRef.current) return;
    const target = neighborAttempt(direction);
    if (!target) return;
    const fromId = attempt.id;
    const current = currentRef.current;
    const frame = neighborFrame(direction);
    const height = measureStage();
    if (
      !pagerEnabled ||
      !current ||
      typeof current.animate !== "function" ||
      height <= 0
    ) {
      displayedIdRef.current = target.id;
      onMove(target);
      return;
    }
    animatingRef.current = true;
    pendingCommitRef.current = { targetId: target.id, direction, fromId };
    viewportRef.current?.classList.remove("is-dragging");
    dragHeightRef.current = null;
    cancelFrameAnimations();
    animateFrame(
      current,
      [
        { transform: `translateY(${fromDy}px)` },
        { transform: `translateY(${-direction * height}px)` },
      ],
      {
        duration: FEED_PUSH_DURATION_MS,
        easing: "cubic-bezier(0.32, 0.72, 0, 1)",
      },
    );
    if (frame) {
      animateFrame(
        frame,
        [
          { transform: `translateY(${direction * height + fromDy}px)` },
          { transform: "translateY(0)" },
        ],
        {
          duration: FEED_PUSH_DURATION_MS,
          easing: "cubic-bezier(0.32, 0.72, 0, 1)",
        },
      );
    }
    clearCommitTimer();
    commitTimer.current = setTimeout(() => {
      commitTimer.current = null;
      animatingRef.current = false;
      cancelFrameAnimations();
      const pending = pendingCommitRef.current;
      pendingCommitRef.current = null;
      setFrameTransform(currentRef.current, null);
      setFrameTransform(prevFrameRef.current, null);
      setFrameTransform(nextFrameRef.current, null);
      // An external selection change (Back button, filter) wins over a
      // still-pending commit: never clobber it with a stale target.
      if (navigationBlockedRef.current || !pending || displayedIdRef.current !== pending.fromId) return;
      // The list itself may have changed under the commit (filter, refresh,
      // removal): only land on the neighbor if it is still the neighbor.
      const live = attemptsRef.current;
      const liveIndex = live.findIndex((item) => item.id === pending.fromId);
      const liveTarget =
        liveIndex >= 0 ? live[liveIndex + pending.direction] : undefined;
      if (!liveTarget || liveTarget.id !== pending.targetId) return;
      displayedIdRef.current = liveTarget.id;
      onMove(liveTarget);
    }, FEED_PUSH_DURATION_MS);
  };

  useEffect(() => {
    if (!navigationBlocked) return;
    clearCommitTimer();
    pendingCommitRef.current = null;
    animatingRef.current = false;
    cancelFrameAnimations();
    setFrameTransform(currentRef.current, null);
    setFrameTransform(prevFrameRef.current, null);
    setFrameTransform(nextFrameRef.current, null);
    displayedIdRef.current = attempt.id;
    viewportRef.current?.classList.remove("is-dragging");
  }, [navigationBlocked]);

  const navigate = (direction: -1 | 1) => {
    if (navigationBlockedRef.current || animatingRef.current) return;
    const next = attempts[index + direction];
    if (!next) return;
    // Buttons/keys take the same push the finger takes, minus the drag.
    if (pagerEnabled) commitPush(direction, 0);
    else onMove(next);
  };
  const dialogRef = useRef<HTMLElement>(null);

  useEffect(() => {
    setSheetOpen(false);
    setSheetExpanded(false);
    setTrayOpen(false);
    setMoreOpen(false);
    setShareOpen(false);
    setCaptionSheet(false);
    // Reels' full screen stays on from one dive to the next, as on Instagram.
    if (!reelsRef.current) setCleanView(false);
    setAspectRatio(9 / 16);
    // A new clip opens with its HUD shown; the hide countdown starts fresh.
    revealHud();
  }, [attempt.id, revealHud]);

  // Reels' full screen belongs to the phone layout: leaving it (a rotated
  // tablet, a wider window) brings the studio's own controls back.
  useEffect(() => {
    if (!reels) setCleanView(false);
  }, [reels]);

  useEffect(() => {
    const neighbors = [index, index + 1, index - 1, index + 2]
      .map(i => attempts[i]?.video_uuid).filter((uuid): uuid is string => Boolean(uuid))
    preparePlaybackWindow(neighbors)
    // A neighbor whose bytes just arrived is parked on its local copy at once.
    let local = neighbors.map(uuid => localPlaybackKey(uuid)).join()
    const unsubscribe = subscribeLocalClips(() => {
      const next = neighbors.map(uuid => localPlaybackKey(uuid)).join()
      if (next === local) return
      local = next
      preparePlaybackWindow(neighbors)
    })
    // The clips around this one come down whole, next first, once this clip
    // shows (or after a short hold): a swipe then lands on bytes in memory.
    let live = true
    const ahead = localClipOrder(attempts, index)
      .map(item => item.video_uuid).filter((uuid): uuid is string => Boolean(uuid))
    const showing = attempt.video_uuid ?? null
    // A clip playing (or about to play) from memory needs the link for
    // nothing else: the next ones start at once. A streaming clip goes first.
    if (showing && (localPlaybackKey(showing) || localCopyPending(showing))) wantLocalClips(ahead, showing)
    else void waitForWarmup().then(() => { if (live) wantLocalClips(ahead, showing) })
    return () => {
      live = false
      unsubscribe()
    }
  }, [attempt.id, attempts, index])
  useEffect(() => () => {
    preparePlaybackWindow([])
    wantLocalClips([])
  }, [])

  // Contain-fit picture box inside the stage, and the zoom that makes it
  // fill the stage like `cover` (1 for landscape clips or a landscape stage).
  useEffect(() => {
    const stage = currentRef.current;
    if (!stage) return;
    const measure = () => {
      const { clientWidth: w, clientHeight: h } = stage;
      if (!w || !h || !aspectRatio) {
        setPicture({ width: 0, height: 0, cover: 1 });
        return;
      }
      const width = Math.min(w, h * aspectRatio);
      const height = Math.min(h, w / aspectRatio);
      setPicture({
        width,
        height,
        // A turned phone shows the whole dive: no crop of the trajectory.
        cover: aspectRatio > 1 || w > h ? 1 : Math.max(w / width, h / height),
      });
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(stage);
    return () => observer.disconnect();
  }, [aspectRatio]);

  // Pinch gesture: the video follows the fingers through CSS variables on the
  // dialog (direct DOM writes, no React renders per move). Release commits to
  // clean or back, and the CSS transitions carry it from the live pose.
  const pinchStartClean = useRef(false);
  const pinchLastClean = useRef(false);
  const writePinchVars = (progress: number, overshoot: number) => {
    const style = dialogRef.current?.style;
    if (!style) return;
    style.setProperty("--clip-pinch-p", String(progress));
    style.setProperty("--clip-pinch-shrink", String(overshoot * PINCH_MAX_SHRINK));
    style.setProperty(
      "--clip-pinch-radius",
      `${Math.min(1, overshoot * 4) * PINCH_MAX_RADIUS_PX}px`,
    );
  };
  const onPinchStart = () => {
    pinchStartClean.current = cleanView;
    pinchLastClean.current = cleanView;
    writePinchVars(cleanView ? 1 : 0, 0);
    setPinching(true);
  };
  const onPinchUpdate = (ratio: number) => {
    const next = pinchState(pinchStartClean.current, ratio);
    pinchLastClean.current = next.clean;
    writePinchVars(next.progress, next.overshoot);
  };
  const onPinchEnd = (cancelled: boolean) => {
    setCleanView(cancelled ? pinchStartClean.current : pinchLastClean.current);
    setPinching(false);
  };
  // Reels pinch (Instagram): spreading the fingers zooms the video under them
  // and fades the overlays; letting go settles back to the full frame with
  // the overlays gone (full screen). Pinching in leaves it.
  const reelsPinch = useRef({ startClean: false, ratio: 1, origin: "" });
  const onReelsPinchStart = () => {
    reelsPinch.current = { startClean: cleanView, ratio: 1, origin: "" };
    writePinchVars(cleanView ? 1 : 0, 0);
    setPinching(true);
  };
  const onReelsPinchUpdate = (ratio: number, center: { x: number; y: number }) => {
    const state = reelsPinch.current;
    state.ratio = ratio;
    const style = dialogRef.current?.style;
    const stage = currentRef.current?.getBoundingClientRect();
    if (!style) return;
    if (!state.origin && stage && picture.width) {
      const x = center.x - stage.left - (stage.width - picture.width) / 2;
      const y = center.y - stage.top - (stage.height - picture.height) / 2;
      state.origin = `${Math.round(x)}px ${Math.round(y)}px`;
      style.setProperty("--reels-zoom-origin", state.origin);
    }
    const zoom = Math.min(4, Math.max(state.startClean ? 0.85 : 1, ratio));
    style.setProperty("--reels-zoom", String(zoom));
    const p = state.startClean
      ? 1 - Math.min(1, Math.max(0, (1 - ratio) / 0.25))
      : Math.min(1, Math.max(0, (ratio - 1) / 0.25));
    style.setProperty("--clip-pinch-p", String(p));
  };
  const onReelsPinchEnd = (cancelled: boolean) => {
    const { startClean, ratio } = reelsPinch.current;
    const clean = cancelled ? startClean : startClean ? ratio > 0.88 : ratio > 1.12;
    if (clean && !startClean) navigator.vibrate?.(10);
    setCleanView(clean);
    setPinching(false);
    // A pinch that starts and ends within one commit never flips `pinching`:
    // this still runs the cleanup below.
    setPinchEnds((count) => count + 1);
  };
  // The live pose is dropped in the same commit that flips the classes, so
  // the transition starts from where the fingers left the video.
  useLayoutEffect(() => {
    if (pinching) return;
    const style = dialogRef.current?.style;
    style?.removeProperty("--clip-pinch-p");
    style?.removeProperty("--clip-pinch-shrink");
    style?.removeProperty("--clip-pinch-radius");
    style?.removeProperty("--reels-zoom");
  }, [pinching, pinchEnds]);

  useEffect(() => {
    const media = window.matchMedia?.(STUDIO_QUERY);
    if (!media) return;
    const update = () => setStudio(media.matches);
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);
  useLayoutEffect(() => {
    panelRef.current?.toggleAttribute("inert", !studio && !panelOpen);
  }, [studio, panelOpen]);
  useModalOverlay(dialogRef, { onClose,
    fallbackFocus: () => document.querySelector<HTMLInputElement>('input[data-dives-search]'),
  });
  useModalOverlay(panelRef, { enabled: panelOpen && !studio, layer: 51, extraRef: scrimRef, onClose: closePanel,
    returnFocus: () => sheetOpener.current ?? commentsButtonRef.current,
  });

  // Slide the rolling warm window so Previous/Next feel instant: status
  // lookups resolve into the shared preview cache (which the player seeds
  // playback from), ready renditions download into the browser HTTP cache
  // inside a bounded, low-priority byte warm, and stale neighbours are
  // cancelled as the window moves.
  useEffect(() => {
    const previous = warmedIndexRef.current;
    warmedIndexRef.current = index;
    const direction: -1 | 0 | 1 = previous === null || previous === index
      ? 0
      : index > previous
        ? 1
        : -1;
    warmAdjacentClips({ nativePlayback: true, attempts, index, direction });
  }, [attempts, index]);

  useEffect(() => {
    const mobile = window.matchMedia?.(MOBILE_PAGER_QUERY);
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    if (!mobile || !reduce) return;
    const update = () => setPagerEnabled(mobile.matches && !reduce.matches);
    update();
    mobile.addEventListener("change", update);
    reduce.addEventListener("change", update);
    return () => {
      mobile.removeEventListener("change", update);
      reduce.removeEventListener("change", update);
    };
  }, []);

  // Adopt external selection changes instantly (browser Back, filters, deep
  // links): park any in-flight drag/commit visuals at rest. Our own commits
  // set displayedIdRef before calling onMove, so they no-op here.
  useEffect(() => {
    if (attempt.id === displayedIdRef.current) return;
    displayedIdRef.current = attempt.id;
    clearCommitTimer();
    pendingCommitRef.current = null;
    cancelFrameAnimations();
    animatingRef.current = false;
    dragHeightRef.current = null;
    viewportRef.current?.classList.remove("is-dragging");
    setFrameTransform(currentRef.current, null);
    setFrameTransform(prevFrameRef.current, null);
    setFrameTransform(nextFrameRef.current, null);
  }, [attempt.id]);

  useEffect(
    () => () => {
      clearCommitTimer();
      pendingCommitRef.current = null;
      cancelFrameAnimations();
    },
    [],
  );

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (!isTopOverlay(dialogRef.current) && !isTopOverlay(panelRef.current)) return;
      const target = event.target as HTMLElement | null;
      const element =
        target && typeof target.closest === "function" ? target : null;
      if (element?.closest(TYPING_TARGET)) return;
      // Any non-typing key (arrows, space, tab) is audience activity: the
      // HUD shows and its countdown restarts.
      revealHud();
      if (event.shiftKey && event.key === "ArrowLeft") {
        if (index > 0) {
          event.preventDefault();
          navigate(-1);
        }
        return;
      }
      if (event.shiftKey && event.key === "ArrowRight") {
        if (index < total - 1) {
          event.preventDefault();
          navigate(1);
        }
        return;
      }
      if (
        event.key === " " &&
        !event.shiftKey &&
        !event.altKey &&
        !event.ctrlKey &&
        !event.metaKey
      ) {
        if (element?.closest(INTERACTIVE_TARGET)) return;
        const video = dialogRef.current?.querySelector("video");
        if (!video) return;
        event.preventDefault();
        // A held key repeats keydown: one deliberate press is one toggle,
        // never a burst — holding space must not play a paused clip again.
        if (event.repeat) return;
        // Report the intent to the player's user-pause latch before
        // toggling: a paused clip is about to play (latch clears), a
        // playing one is about to pause (latch sets).
        userIntentRef.current?.(video.paused ? "play" : "pause");
        if (video.paused) {
          void video.play()?.catch(() => {});
        } else {
          video.pause();
        }
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose, onMove, attempts, index, total, panelOpen, revealHud]);

  const lang = i18n.language?.startsWith("fr") ? "fr" : "en";
  const fullName = diveCodeName(attempt.dive_code, lang);
  const diveName = fullName === attempt.dive_code ? "" : fullName;
  const ddFact = attempt.official_dd ? `DD ${scoreNumber(attempt.official_dd, i18n.language)}` : null;
  const facts = [
    `${attempt.height} ${platformTypeName(attempt.platform_type)}`,
    ddFact,
    attempt.is_sync ? "SYNC" : t("analysis.individual"),
    ...modifiersFor(attempt),
    attemptDate(attempt),
  ].filter(Boolean);
  const description = attempt.notes || attempt.raw_caption;
  // Reels caption: who dove (the "username" row) and one line of facts.
  // Who dove: the clip's diver (name, picture, profile) when the server says;
  // older payloads only carry the caption name, and no name means the viewer.
  const diver = attempt.divers?.[0];
  const authorIdentity = diver
    ? { display_name: diver.display_name ?? t("clipViewer.aPartner"), avatar_url: diver.avatar_url, avatar_hud: diver.avatar_hud }
    : attempt.person_name
      ? { display_name: attempt.person_name }
      : { display_name: user?.display_name || t("reactions.you"), avatar_url: user?.avatar_url, avatar_hud: user?.avatar_hud };
  // A synchro dive shows both partners, Instagram-collab style.
  const shown = attempt.divers?.length
    ? attempt.divers.slice(0, 2).map((person, i) => ({
      key: `${person.diver_id ?? "partner"}-${i}`, user_id: person.user_id,
      display_name: person.display_name ?? t("clipViewer.aPartner"),
      avatar_url: person.avatar_url, avatar_hud: person.avatar_hud,
    }))
    : [{ key: "author", user_id: null, ...authorIdentity }];
  const collab = shown.length > 1;
  // In the player the block is touch-transparent (tapOnAuthor reads
  // data-profile); in the caption sheet the pictures are links.
  const authorAvatars = (linked: boolean) => (
    <span className={`reels-author-avatars${collab ? " is-collab" : ""}`}>
      {shown.map((person) => linked && person.user_id != null ? (
        <Link key={person.key} to={`/users/${person.user_id}`} tabIndex={-1} aria-hidden="true">
          <MemberAvatar member={person} size={collab ? 30 : 40} />
        </Link>
      ) : (
        <span key={person.key} data-profile={person.user_id ?? undefined}>
          <MemberAvatar member={person} size={collab ? 30 : 40} />
        </span>
      ))}
    </span>
  );
  const authorNames = (id?: string) => (
    <span id={id} className="reels-author-names" title={shown.map((person) => person.display_name).join(` ${t("clipViewer.and")} `)}>
      {shown.map((person, i) => (
        <React.Fragment key={person.key}>
          {i > 0 && <span className="reels-author-and"> {t("clipViewer.and")} </span>}
          {person.user_id != null
            ? <Link className="reels-author-name" to={`/users/${person.user_id}`} data-profile={person.user_id}>{person.display_name}</Link>
            : <span className="reels-author-name">{person.display_name}</span>}
        </React.Fragment>
      ))}
    </span>
  );
  const momentLine = attempt.moment
    ? t(`clipViewer.moment.${attempt.moment.kind}`, {
      code: attempt.moment.dive_code, height: attempt.moment.height.replace(/^(\d+(?:\.\d+)?)m$/i, "$1 m"),
    })
    : null;
  const captionLine = [
    attemptDay(attempt, "d MMM", "HH:mm"),
    attempt.height,
    attempt.official_dd ? `DD ${scoreNumber(attempt.official_dd, i18n.language)}` : null,
    attempt.is_sync ? "SYNC" : null,
    ...modifiersFor(attempt),
  ].filter(Boolean).join(" · ");
  const canShare = Boolean(user || (attempt.can_manage && attempt.video_uuid));
  const shareButton = canShare && (
    <ShareDiveButton key={attempt.id} id={attempt.id} allowLink={!!(attempt.can_manage && attempt.video_uuid)} allowDm={!!user} />
  );
  const downloadButton = user && attempt.video_uuid && (
    <DownloadDiveButton key={`download-${attempt.id}`} id={attempt.id} videoUuid={attempt.video_uuid} reels={reels} />
  );
  // Inside the code's own analysis the same action returns to it on this dive.
  const analysisLink = onAnalyse ? (
    <button type="button" className="clip-action-analyse" onClick={() => onAnalyse(attempt)} aria-label={t("clipViewer.analysis")}>
      <BarChart3 size={studio ? 18 : 25} />
      <span>{t("clipViewer.analysis")}</span>
    </button>
  ) : (
    <Link
      to={`/dives/analysis/${attempt.dive_code}?attempt=${attempt.id}`}
      state={{ returnTo: `${location.pathname}${location.search}` }}
      className="clip-action-analyse"
      aria-label={t("clipViewer.analysis")}
      {...analysisIntent}
    >
      <BarChart3 size={studio ? 18 : 25} />
      <span>{t("clipViewer.analysis")}</span>
    </Link>
  );
  const tabs: Array<[PanelTab, string, boolean]> = [
    ...(user
      ? [["evaluation", t("clipViewer.tabEvaluation"), evaluation.data?.state === "open"] as [PanelTab, string, boolean]]
      : []),
    ["comments", t("clipViewer.comments"), false],
    ...(social?.reactions ? [["reactions", t("clipViewer.reactions"), false] as [PanelTab, string, boolean]] : []),
    ["details", t("clipViewer.details"), false],
  ];
  // The server says whose plongeon it is (an admin may manage one that is not theirs).
  // Before the server says, an admin's can_manage is no proof of ownership.
  const ownDive = social?.own ?? (!user?.is_admin && Boolean(attempt.can_manage));
  const received = REACTIONS.filter((reaction) => (social?.reactions?.[reaction.kind]?.count ?? 0) > 0);
  const reactionTotal = received.reduce((sum, reaction) => sum + (social?.reactions?.[reaction.kind]?.count ?? 0), 0);
  const myReaction = received.find((reaction) => social?.reactions?.[reaction.kind]?.mine);
  const pickReaction = (kind: ReactionKind) => {
    const adding = !social?.reactions?.[kind]?.mine;
    if (adding) {
      rememberReaction(kind);
      setBurst({ id: Date.now(), emoji: REACTION_BY_KIND[kind]?.emoji ?? "" });
    }
    setTrayOpen(false);
    void react(kind);
  };
  const reactTo = (kind: ReactionKind) => {
    void react(kind);
  };
  const closeTray = useCallback(() => {
    setTrayOpen(false);
    revealHud();
  }, [revealHud]);
  // Playback behind a sheet, tray or menu is not watching (feeds measure it).
  const covered = (!studio && sheetOpen) || shareOpen || moreOpen || trayOpen;
  useEffect(() => {
    feedRef.current?.onCoveredChange?.(covered);
  }, [covered]);
  useEffect(() => {
    if (!burst) return;
    const timer = setTimeout(() => setBurst(null), 1400);
    return () => clearTimeout(timer);
  }, [burst]);
  // The count moves at once; the bandeau catches up from the server.
  const updateCommentCount = (delta: number) => {
    if (delta > 0) noteSocial();
    setSocial((value) =>
      value
        ? { ...value, comment_count: Math.max(0, value.comment_count + delta) }
        : value,
    );
    void refreshSocial();
  };
  const speedSelect = (
    <label className="clip-speed">
      <span className="sr-only">{t("clipNav.speed")}</span>
      <select
        aria-label={t("clipNav.playbackSpeed")}
        value={playbackRate}
        onChange={(event) => onPlaybackRateChange(Number(event.target.value))}
      >
        {PLAYBACK_RATES.map((rate) => (
          <option key={rate} value={rate}>
            {fmtRate(rate)}
          </option>
        ))}
      </select>
    </label>
  );

  return (
    <div
      className="fixed inset-0 z-50 overscroll-none bg-app"
      role="presentation"
      // The whole viewer is one activity surface for the auto-hiding HUD:
      // taps, swipes and scrubs bubble here, and a moving mouse is audience
      // activity even when it hovers without pressing.
      onPointerDown={revealHud}
      onPointerMove={revealHud}
      // Focus counts too, so keyboard users never tab into invisible chrome.
      onFocus={revealHud}
    >
      <section
        ref={dialogRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-labelledby={reels ? "clip-viewer-author clip-viewer-title" : "clip-viewer-title"}
        data-testid="clip-viewer"
        className={`clip-viewer${workflow ? ` is-workflow${workflow.navigationDisabled ? " is-workflow-editing" : ""}` : ""}${studio ? " is-studio" : ""}${cleanView ? " is-clean" : ""}${pinching ? " is-pinching" : ""}${hudVisible ? "" : " is-hud-hidden"}${trayOpen && !studio ? " is-reacting" : ""}${reels ? " is-reels" : ""}${reels && (sheetOpen || shareOpen) ? " is-sheet-open" : ""}${reels && sheetOpen && sheetExpanded ? " is-sheet-expanded" : ""}${reels && moreOpen ? " is-more-open" : ""}`}
      >
        <header className="clip-header">
          <button
            type="button"
            onClick={onClose}
            aria-label={workflow?.backLabel ?? t("notFound.backToLibrary")}
            className="clip-back"
          >
            <ArrowLeft size={20} />
            <span>{workflow?.backLabel ?? t("nav.dives")}</span>
          </button>
          {workflow && <h2 id="clip-viewer-title" className="clip-workflow-title">{workflow.title}</h2>}
          <div className="clip-header-end">
            {studio && speedSelect}
            {feedTabs ? (
              <nav className="clip-feed-tabs" aria-label={t("forYou.tabs")}>
                {(["forYou", "mine"] as const).map((tab) => (
                  <button key={tab} type="button" aria-current={feedTabs.active === tab ? "page" : undefined}
                    onClick={() => { if (feedTabs.active !== tab) feedTabs.onSelect(tab); }}>
                    {t(tab === "forYou" ? "forYou.title" : "forYou.mine")}
                  </button>
                ))}
              </nav>
            ) : feed ? (
              <span className="clip-counter clip-feed-title">{feed.title}</span>
            ) : (
            <span className="clip-counter" aria-live="polite" aria-atomic="true" title={t("clipNav.positionAria", { index: index + 1, total })}>
              <span className="sr-only">{workflow?.positionLabel ?? t("clipNav.positionAria", { index: index + 1, total })}</span>
              <span className="clip-counter-fraction" aria-hidden="true">{workflow?.positionLabel ?? <><b>{index + 1}</b> / {total}</>}</span>
            </span>
            )}
          </div>
        </header>
        {feed && (
          <div className="clip-feed-status" role="status" aria-live="polite" aria-atomic="true">
            {feed.status}
          </div>
        )}
        <div className="clip-layout">
          {(studio || workflow?.history) && (
            <ClipFilmstrip attempt={attempt} attempts={attempts} onSelect={onMove} history={workflow?.history} disabled={navigationBlocked} />
          )}
          <div className="clip-stage-column">
          <div className="clip-stage-row">
          {studio && (
            <button
              type="button"
              className="clip-step"
              onClick={() => navigate(-1)}
              disabled={navigationBlocked || index <= 0}
              aria-label={t("clipNav.previous")}
              title={`${t("clipNav.previous")} (Shift+←)`}
            >
              <ChevronLeft size={20} />
            </button>
          )}
          <div ref={viewportRef} className="clip-stage-viewport">
            {pagerEnabled && prevAttempt && (
              <ClipNeighborFrame
                key={prevAttempt.id}
                attempt={prevAttempt}
                position="prev"
                frameRef={prevFrameRef}
              />
            )}
          <div
            ref={currentRef}
            className="clip-stage"
            data-orientation={aspectRatio > 1 ? "landscape" : "portrait"}
            style={
              {
                "--clip-aspect": aspectRatio,
                "--clip-cover-scale": workflow ? 1 : picture.cover,
                ...(picture.width
                  ? {
                      "--clip-pic-w": `${picture.width}px`,
                      "--clip-pic-h": `${picture.height}px`,
                    }
                  : {}),
              } as React.CSSProperties
            }
          >
            {attempt.video_uuid ? (
              <DiveVideoPlayer
                key={attempt.id}
                diveCode={attempt.dive_code}
                height={attempt.height}
                videoUuid={attempt.video_uuid}
                playbackRate={playbackRate}
                onPlaybackRateChange={studio ? undefined : onPlaybackRateChange}
                immersive
                onAspectRatioChange={setAspectRatio}
                onLike={() => void like(true)}
                onNavigate={navigate}
                dragEnabled={pagerEnabled && !navigationBlocked}
                onDragUpdate={applyDrag}
                onDragEnd={endDrag}
                onPinchStart={reels ? onReelsPinchStart : onPinchStart}
                onPinchUpdate={reels ? onReelsPinchUpdate : onPinchUpdate}
                onPinchEnd={reels ? onReelsPinchEnd : onPinchEnd}
                onTapAt={reels ? tapOnAuthor : undefined}
                onHudPauseChange={onHudPausedChange}
                onHudPressChange={onHudPressChange}
                intentRef={userIntentRef}
                reels={reels}
                qualitySlot={qualitySlot}
                sheetMuteSlot={sheetMuteSlot}
                onUserSeek={feed?.onUserSeek}
                onPresentedVideo={feed?.onVideo ? (video) => feedRef.current?.onVideo?.(attempt.id, video) : undefined}
                // Instagram loops the clip while a sheet or overlay is up:
                // the feed never moves under a comment being written.
                autoScroll={reels && autoScroll && !navigationBlocked && index < total - 1
                  && !(sheetOpen || shareOpen || moreOpen || trayOpen)}
              />
            ) : (
              <div className="clip-no-media">
                {t("clipViewer.noLinkedClip")}
                {(workflow || reels) && <ImmersiveControls videoRef={noMediaVideo} playbackRate={playbackRate} mediaPresented={false} gestureOnly onNavigate={navigate} dragEnabled={pagerEnabled && !navigationBlocked} onDragUpdate={applyDrag} onDragEnd={endDrag} />}
              </div>
            )}
            {!studio && !reels && (
              <>
            <div className="clip-stage-shade" />
            <div className="clip-caption">
              {/* Triage workflows have no comments or reactions panel to open. */}
              <div className="clip-caption-score">
                <span className={`clip-score is-${attempt.performance}`}>{performanceLabel(attempt.performance)}</span>
                {ratingPhases(attempt) && <span>{ratingPhases(attempt)}</span>}
                {attempt.visibility === "private" && (
                  <span className="clip-private" aria-label={t("clipViewer.private")} title={t("clipViewer.private")}><Lock size={12} aria-hidden="true" /></span>
                )}
              </div>
              <h2 id="clip-viewer-title">
                {attempt.dive_code}
                <span>{attemptDay(attempt, "d MMM", "HH:mm")}</span>
                {attempt.person_name
                  ? <span title={attempt.person_name}>{attempt.person_name}</span>
                  : null}
              </h2>
              {socialError && (
                <p className="clip-social-error" role="alert">
                  {socialError} <button onClick={retry}>{t("common.retry")}</button>
                </p>
              )}
            </div>
              </>
            )}
            {reels && (
              <>
            <div className="clip-stage-shade" />
            <div className="clip-actions reels-rail">
              <button
                type="button"
                className="reels-like"
                // The count is read with the name: the visible number is not.
                aria-label={withCount(t("clipViewer.likeDive"), social?.like_count)}
                aria-pressed={social?.liked ?? false}
                disabled={!social || socialBusy}
                onClick={() => void like(!social?.liked)}
              >
                <Heart size={28} fill={social?.liked ? "currentColor" : "none"} />
                <span>{social?.like_count || ""}</span>
              </button>
              <button
                type="button"
                ref={commentsButtonRef}
                aria-label={withCount(t("clipViewer.comments"), social?.comment_count)}
                aria-expanded={commentsOpen}
                aria-controls="clip-review-panel"
                onClick={(event) => (commentsOpen ? closePanel() : openSheet("comments", event.currentTarget))}
              >
                <MessageCircle size={28} />
                <span>{social?.comment_count || ""}</span>
              </button>
              {/* Always in the rail (disabled until the counts arrive), so
                  like and comments never move under a finger. */}
              {(
                <div className="reels-rail-item">
                <button
                  type="button"
                  ref={reactButtonRef}
                  className="clip-action-react"
                  aria-label={ownDive ? t("clipViewer.reactions") : t("reactions.trayTitle")}
                  aria-expanded={ownDive ? reactionsOpen : trayOpen}
                  disabled={!social?.reactions || (socialBusy && !ownDive)}
                  onClick={() => {
                    if (ownDive) {
                      if (reactionsOpen) closePanel();
                      else openSheet("reactions", reactButtonRef.current);
                    } else setTrayOpen((open) => !open);
                  }}
                >
                  {/* Instagram's rail stays monochrome: a white glyph, with the
                      viewer's own pick as a small badge once they reacted. */}
                  {myReaction || ownDive ? <Smile size={28} /> : <SmilePlus size={28} />}
                  {myReaction && <b className="reels-react-badge" aria-hidden="true">{myReaction.emoji}</b>}
                </button>
                {/* Like Instagram's like count: the number opens who reacted. */}
                <button
                  type="button"
                  className="reels-rail-count"
                  aria-label={t("reactions.whoCount", { count: reactionTotal })}
                  aria-expanded={reactionsOpen}
                  disabled={!reactionTotal}
                  onClick={(event) => (reactionsOpen ? closePanel() : openSheet("reactions", event.currentTarget))}
                >
                  {reactionTotal || ""}
                </button>
                </div>
              )}
              {canShare && (
                <ShareDiveButton key={attempt.id} id={attempt.id} reels onOpenChange={setShareOpen} muteSlotRef={setSheetMuteSlot} allowLink={!!(attempt.can_manage && attempt.video_uuid)} allowDm={!!user} />
              )}
              <button
                type="button"
                ref={moreButtonRef}
                className="reels-more"
                aria-label={t("clipViewer.moreOptions")}
                aria-haspopup="dialog"
                aria-expanded={moreOpen}
                onClick={() => setMoreOpen(true)}
              >
                <MoreLines />
              </button>
              {analysisLink}
            </div>
            <div className="clip-caption reels-caption">
              <ReactionTicker
                recent={social?.recent}
                meId={user?.user_id}
                onOpen={(item, opener) => openSheet(item.type === "comment" ? "comments" : "reactions", opener)}
              />
              {momentLine && <p className="reels-moment">{momentLine}</p>}
              <div className="reels-author" ref={authorRef}>
                {authorAvatars(false)}
                <div className="reels-author-lines">
                  <div className="reels-author-row">
                    {authorNames("clip-viewer-author")}
                    {attempt.visibility === "private" && (
                      <span className="clip-private" aria-label={t("clipViewer.private")} title={t("clipViewer.private")}><Lock size={12} aria-hidden="true" /></span>
                    )}
                    {attempt.performance && <span className={`reels-rating is-${attempt.performance}`}>{performanceLabel(attempt.performance)}</span>}
                  </div>
                  <h2 id="clip-viewer-title" className="reels-dive-line">
                    <DiveGlyph />
                    <b>{attempt.dive_code}</b>
                    {diveName ? <span> · {diveName}</span> : null}
                  </h2>
                </div>
              </div>
              <button
                ref={captionTextRef}
                type="button"
                className="reels-text"
                aria-haspopup="dialog"
                aria-expanded={captionSheet && sheetOpen}
                onClick={(event) => openCaptionSheet(event.currentTarget)}
              >
                {description && description !== captionLine ? description : captionLine}
              </button>
              {socialError && (
                <p className="clip-social-error" role="alert">
                  {socialError} <button onClick={retry}>{t("common.retry")}</button>
                </p>
              )}
            </div>
            {cleanView && !pinching && (
              <button type="button" className="reels-exit-clean" aria-label={t("clipViewer.exitFullscreen")} onClick={() => setCleanView(false)}>
                <Minimize size={20} />
              </button>
            )}
            {burst && (
              <span key={burst.id} className="reaction-burst" aria-hidden="true">
                <i>{burst.emoji}</i><i>{burst.emoji}</i><i>{burst.emoji}</i>
              </span>
            )}
              </>
            )}
          </div>
          {pagerEnabled && nextAttempt && (
            <ClipNeighborFrame
              key={nextAttempt.id}
              attempt={nextAttempt}
              position="next"
              frameRef={nextFrameRef}
            />
          )}
          </div>
          {studio && (
            <button
              type="button"
              className="clip-step"
              onClick={() => navigate(1)}
              disabled={navigationBlocked || index >= total - 1}
              aria-label={t("clipNav.next")}
              title={`${t("clipNav.next")} (Shift+→)`}
            >
              <ChevronRight size={20} />
            </button>
          )}
          </div>
          </div>
          {panelOpen && !studio && (
            <button
              type="button"
              tabIndex={-1}
              ref={scrimRef}
              className="clip-panel-scrim"
              aria-label={t("clipViewer.closeDetailsAndComments")}
              onClick={closePanel}
            />
          )}
          {workflow && <aside className="clip-workflow">{workflow.content}</aside>}
          {!workflow && <aside
            ref={panelRef}
            tabIndex={-1}
            id="clip-review-panel"
            {...(panelOpen && !studio ? { role: "dialog", "aria-modal": true } : {})}
            className={`clip-panel ${panelOpen ? "is-open" : ""}${reels && sheetExpanded ? " is-expanded" : ""}`}
            aria-label={reels
              ? (captionSheet && panelTab === "comments" ? attempt.dive_code : tabs.find(([key]) => key === panelTab)?.[1] ?? t("clipViewer.diveDetails"))
              : t("clipViewer.diveDetails")}
            {...(reels && panelOpen ? sheetDragHandlers : {})}
          >
            {/* The small video's sound button sits just above the sheet, inside
                it so the open sheet (a modal) keeps it reachable (Instagram). */}
            {reels && panelOpen && !sheetExpanded && <div className="reels-sheet-mute-slot" ref={setSheetMuteSlot} />}
            {studio ? (
              <>
                <div className="clip-panel-summary">
                  <div className="clip-panel-title">
                    <h2 id="clip-viewer-title">{attempt.dive_code}</h2>
                    <span className="clip-panel-score">{performanceLabel(attempt.performance)}</span>
                  </div>
                  {diveName && <p className="clip-panel-name">{diveName}</p>}
                  {/* Diver attribution: shown only when the data carries a
                      name — its absence (own library) is never interpreted. */}
                  {attempt.person_name && (
                    <p className="clip-panel-diver" title={attempt.person_name}>
                      {attempt.person_name}
                    </p>
                  )}
                  <p className="clip-panel-facts">{facts.join(" · ")}</p>
                </div>
                <div className="clip-panel-actions">
                  <button
                    type="button"
                    aria-label={t("clipViewer.likeDive")}
                    aria-pressed={social?.liked ?? false}
                    disabled={!social || socialBusy}
                    onClick={() => void like(!social?.liked)}
                  >
                    <Heart size={18} fill={social?.liked ? "currentColor" : "none"} />
                    <span>{social?.like_count ?? 0}</span>
                  </button>
                  {shareButton}
                  {downloadButton}
                  {analysisLink}
                </div>
                <ReactionChips social={social} own={ownDive} busy={socialBusy} onReact={reactTo} />
                {feed && (
                  <div className="clip-feed-actions" role="group" aria-label={feed.title}>
                    <button type="button" disabled={feed.saving || feed.more} onClick={feed.onMore}>
                      <ThumbsUp size={16} aria-hidden="true" fill={feed.more ? "currentColor" : "none"} />
                      <span>{t("forYou.more")}</span>
                    </button>
                    <button type="button" disabled={feed.saving} onClick={feed.onHide}>
                      <EyeOff size={16} aria-hidden="true" />
                      <span>{t("forYou.hide")}</span>
                    </button>
                  </div>
                )}
                {socialError && (
                  <p className="clip-social-error" role="alert">
                    {socialError} <button onClick={retry}>{t("common.retry")}</button>
                  </p>
                )}
              </>
            ) : (
              <div className="clip-panel-heading">
                <h3 className={reels && captionSheet && panelTab === "comments" ? "sr-only" : undefined}>
                  {reels ? tabs.find(([key]) => key === panelTab)?.[1] : attempt.dive_code}
                </h3>
                <button
                  type="button"
                  className="clip-panel-close"
                  aria-label={t("clipViewer.closePanel")}
                  onClick={closePanel}
                >
                  <X size={20} />
                </button>
              </div>
            )}
            <div
              className="clip-panel-tabs"
              role="tablist"
              aria-label={t("clipViewer.diveDetails")}
              onKeyDown={(event) => {
                const idx = tabs.findIndex(([key]) => key === panelTab);
                if (idx < 0) return;
                let nextIdx = -1;
                if (event.key === "ArrowRight") nextIdx = (idx + 1) % tabs.length;
                else if (event.key === "ArrowLeft") nextIdx = (idx - 1 + tabs.length) % tabs.length;
                else if (event.key === "Home") nextIdx = 0;
                else if (event.key === "End") nextIdx = tabs.length - 1;
                if (nextIdx < 0) return;
                event.preventDefault();
                const nextKey = tabs[nextIdx][0];
                setTab(nextKey);
                document.getElementById(`clip-tab-${nextKey}`)?.focus();
              }}
            >
              {tabs.map(([key, label, pending]) => (
                <button
                  key={key}
                  type="button"
                  role="tab"
                  id={`clip-tab-${key}`}
                  tabIndex={panelTab === key ? 0 : -1}
                  aria-selected={panelTab === key}
                  aria-controls="clip-panel-body"
                  className={pending && panelTab !== key ? "has-pending" : undefined}
                  onClick={() => setTab(key)}
                >
                  {label}
                  {/* The count must not weld to the label ("Comments0"):
                      an empty sr-only separator keeps AX reading "Comments 0"
                      while the badge styling stays untouched. */}
                  {key === "comments" && social ? <><span className="sr-only">{' '}</span><span>{social.comment_count}</span></> : null}
                  {key === "reactions" && reactionTotal ? <><span className="sr-only">{' '}</span><span>{reactionTotal}</span></> : null}
                  {pending && panelTab !== key ? <span className="sr-only">{t("clipViewer.toRate")}</span> : null}
                </button>
              ))}
            </div>
            <div className="clip-panel-scroll" id="clip-panel-body" role={reels ? undefined : "tabpanel"} aria-labelledby={reels ? undefined : `clip-tab-${panelTab}`}>
              {panelTab === "evaluation" ? (
                <ClipEvaluation
                  attempt={attempt}
                  evaluation={evaluation.data}
                  error={evaluation.error}
                  onReload={evaluation.reload}
                  onRated={evaluation.setData}
                  onUpdate={onUpdate}
                />
              ) : panelTab === "comments" ? (
                <>
                {reels && captionSheet && (
                  <section className="reels-caption-sheet">
                    <div className="reels-author">
                      {authorAvatars(true)}
                      <div className="reels-author-lines">
                        <div className="reels-author-row">
                          {authorNames()}
                          {attempt.visibility === "private" && (
                            <span className="clip-private" aria-label={t("clipViewer.private")}><Lock size={12} aria-hidden="true" /></span>
                          )}
                        </div>
                        <p className="reels-dive-line"><DiveGlyph /><b>{attempt.dive_code}</b>{diveName ? <span> · {diveName}</span> : null}</p>
                      </div>
                      {analysisLink}
                    </div>
                    {momentLine ? <p className="reels-caption-body reels-moment-body">{momentLine}</p> : null}
                    {description ? <p className="reels-caption-body">{description}</p> : null}
                    {ratingPhases(attempt) ? <p className="reels-caption-body">{ratingPhases(attempt)}</p> : null}
                    <time className="reels-caption-time" dateTime={attempt.dive_datetime}>{diveWhen(attempt.dive_datetime)}</time>
                    <div className="reels-caption-chips">
                      {attempt.performance && <span className={`reels-chip is-${attempt.performance}`}>{performanceLabel(attempt.performance)}</span>}
                      {facts.slice(0, -1).map((fact) => fact === ddFact
                        // The official-formula DD opens the DD table at this dive and height.
                        ? <Link key={String(fact)} className="reels-chip" to={`/dd?code=${encodeURIComponent(attempt.dive_code)}&height=${encodeURIComponent(attempt.height)}`}>{fact}</Link>
                        : <span key={String(fact)} className="reels-chip">{fact}</span>)}
                      <button type="button" className="reels-chip" onClick={() => openSheet("details")}>
                        <Info size={15} aria-hidden="true" />{t("clipViewer.diveDetails")}
                      </button>
                    </div>
                    <h3 className="reels-caption-comments">{t("clipViewer.comments")}</h3>
                  </section>
                )}
                <ClipComments key={attempt.id} id={attempt.id} onCountChange={updateCommentCount} quickEmojis={reels ? COMMENT_EMOJIS : undefined} me={reels ? user ?? undefined : undefined} />
                </>
              ) : panelTab === "reactions" ? (
                <ReactionPeople key={attempt.id} id={attempt.id} social={social} own={ownDive} busy={socialBusy}
                  meId={user?.user_id} onReact={reactTo} chips={!studio} />
              ) : (
                <div className="clip-details-tab">
                  {attempt.can_manage && onUpdate && onDelete ? (
                    <section className="clip-section">
                      <DiveManagement key={attempt.id} attempt={attempt} onUpdate={onUpdate} />
                    </section>
                  ) : attempt.notes && attempt.notes !== attempt.raw_caption ? (
                    <section className="clip-section clip-panel-description">
                      <span className="clip-eyebrow">{t("clipViewer.description")}</span>
                      <p>{attempt.notes}</p>
                    </section>
                  ) : null}
                  {(attempt.can_manage && onUpdate) || downloadButton ? (
                    <section className="clip-section">
                      <span className="clip-eyebrow">{t("diveManagement.sharing")}</span>
                      {attempt.can_manage && onUpdate ? (
                        <>
                          <DiveVisibilityControl key={`visibility-${attempt.id}`} attempt={attempt} onUpdate={onUpdate} />
                          <FederateDiveControl key={`fediverse-${attempt.id}`} attempt={attempt} onUpdate={onUpdate} />
                        </>
                      ) : (
                        <p className="clip-setting">
                          <span>{attempt.visibility === "private" ? t("clipViewer.privateDive") : t("clipViewer.publicDive")}</span>
                        </p>
                      )}
                      {!studio && downloadButton ? <div className="clip-download-row">{downloadButton}</div> : null}
                    </section>
                  ) : (
                    <p className="clip-setting">
                      <span>{attempt.visibility === "private" ? t("clipViewer.privateDive") : t("clipViewer.publicDive")}</span>
                    </p>
                  )}
                  <section className="clip-section">
                    <span className="clip-eyebrow">{t("diveManagement.info")}</span>
                    <ClipDetails attempt={attempt} open />
                  </section>
                  {attempt.can_manage && onDelete ? (
                    <section className="clip-section">
                      <DeleteDive key={`delete-${attempt.id}`} attempt={attempt} onDelete={onDelete} />
                    </section>
                  ) : null}
                </div>
              )}
            </div>
          </aside>}
        </div>
        {/* Reels has no buttons for this (swipe and arrows do it); they stay
            for keyboards and screen readers, shown when focused. */}
        {!studio && (
          <footer className={`clip-navigation${reels ? " is-assistive" : ""}`}>
            <ClipViewerNavigation
              index={index}
              disabled={navigationBlocked}
              positionLabel={workflow?.positionLabel}
              total={total}
              onPrevious={() => navigate(-1)}
              onNext={() => navigate(1)}
            />
          </footer>
        )}
        {reels && moreOpen && (
          <ClipMoreSheet
            onClose={() => setMoreOpen(false)}
            returnFocus={() => moreButtonRef.current}
            onOpenDetails={() => { setMoreOpen(false); openSheet("details", moreButtonRef.current); }}
            onOpenEvaluation={user ? () => { setMoreOpen(false); openSheet("evaluation", moreButtonRef.current); } : undefined}
            evaluationPending={evaluation.data?.state === "open"}
            playbackRate={playbackRate}
            onPlaybackRateChange={onPlaybackRateChange}
            qualityRef={setQualitySlot}
            download={downloadButton || null}
            onFullscreen={() => { setMoreOpen(false); setCleanView(true); }}
            autoScroll={autoScroll}
            onAutoScrollChange={setAutoScroll}
            feed={feed ? {
              saving: feed.saving,
              more: feed.more,
              onMore: () => { setMoreOpen(false); feed.onMore(); },
              onHide: () => { setMoreOpen(false); feed.onHide(); },
            } : undefined}
          />
        )}
        {/* Over the whole viewer (header and footer too), like a story reply. */}
        {!studio && trayOpen && !ownDive && (
          <ReactionTray
            social={social}
            performance={attempt.performance}
            moment={attempt.moment?.kind}
            busy={socialBusy}
            me={user ?? undefined}
            onReact={pickReaction}
            onSay={async (body) => {
              const sent = await say(body);
              if (sent) {
                noteSocial();
                setBurst({ id: Date.now(), emoji: "💬" });
              }
              return sent;
            }}
            onClose={closeTray}
            returnFocus={() => reactButtonRef.current}
          />
        )}
      </section>
    </div>
  );
}

/** Instagram's "more" glyph: two lines, the lower one shorter. */
function MoreLines() {
  return (
    <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
      <path d="M4 9h16M4 15h11" />
    </svg>
  );
}

/** Stands where Reels shows its music note: a plongeur going in. */
function DiveGlyph() {
  return (
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 3v11M8 10l4 4 4-4M4 20c2.5-2 5.5-2 8 0s5.5 2 8 0" />
    </svg>
  );
}

/** Instagram's caption time: "il y a 3 heures" for a recent dive, the date after a week. */
function diveWhen(iso: string): string {
  const at = Date.parse(iso);
  if (!Number.isFinite(at)) return "";
  const now = Date.now();
  if (now - at < 7 * 24 * 3600 * 1000) {
    return formatDistanceToNow(Math.min(at, now), { addSuffix: true, locale: appLocale() });
  }
  return format(at, "d MMMM yyyy", { locale: appLocale() });
}

/** A rail button's name with its visible count: "Comments, 4". */
function withCount(label: string, count: number | undefined): string {
  return count ? `${label}, ${count}` : label;
}
