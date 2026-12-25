import { canPrefetch } from '../hooks/useNavigationIntent'
import { takeIntentData } from '../services/intentCache'
import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react'
import { flushSync } from 'react-dom'
import { Link, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import {
  ArrowLeft,
  Check,
  CloudOff,
  Download,
  ListFilter,
  Maximize2,
  MessageSquare,
  Minimize2,
  Pause,
  Pencil,
  Play,
  RotateCcw,
  Scissors,
  SkipForward,
  SlidersHorizontal,
  Undo2,
  Volume2,
  VolumeX,
  X,
  Zap,
} from 'lucide-react'
import PageLoading from '../components/PageLoading'
import ProgressMeter from '../components/ProgressMeter'
import { MobileShellActions } from '../navigation/mobileShellActions'
import { useBottomAction, useMobileViewport } from '../navigation/useMobileNavigation'
import { framesRendered } from '../components/session-video/playability'
import { TriageAutocomplete, TriageDiverPicker } from '../components/session-video/TriageAutocomplete'
import { useVideoPinchZoom } from '../components/session-video/useVideoPinchZoom'
import { TriageJourney, type JourneyCard } from '../components/session-video/TriageJourney'
import { TriageAssignBar, type AssignMode } from '../components/session-video/TriageAssignBar'
import { TriageDiverSearch } from '../components/session-video/TriageDiverSearch'
import { isNameKey, rankDivers } from '../components/session-video/diverTypeAhead'
import { nextReview, solveSession } from '../components/session-video/diverSession'
import { decodeLikeness, sortable, type Likeness, type LocalState, type Sorted } from '../components/session-video/diverLikeness'
import { rankRotation, type RotationEntry } from '../components/session-video/diverRotation'
import { triageTelemetry } from '../services/triageTelemetry'
import { triageLocal, useStoreVersion, useWantedMedia } from '../services/triageLocal'
import type { OutboxKind } from '../services/triageOutbox'
import { useAuth } from '../contexts/AuthContext'
import {
  downloadVideoGroundTruth,
  formatClipTime,
  getClipTriageCandidate,
  getSessionLikeness,
  getClipTriageReviewPace,
  getClipTriageSummary,
  listClipTriageCandidates,
  listClipTriageDivers,
  listClipTriageSessions,
  patchClipCandidate,
  readyTriagePreviews,
  retryClipExtraction,
  type CandidatePatch,
  type ClipCandidate,
  type ClipApparatus,
  type ClipModifier,
  type ClipTriageSessionSummary,
  type ClipTriageSummary,
  type ReviewPace,
  type TriageDiver,
} from '../services/clipTriageApi'
import { performanceLabel } from '../utils/attemptPresentation'
import { gradeForScore, performanceScore10 } from '../utils/performanceScoring'
import { estimateReviewSeconds, queueProgress } from './clipTriageProgress'
import './ClipTriage.css'
import { atLastFrame, frameStepTracker, loopRestartTime, noteVideoFrame } from '../utils/videoLoop'

const HEIGHTS = ['1m', '3m', '5m', '7.5m', '10m'] as const
const APPARATUSES = ['springboard', 'platform'] as const
const TRIAGE_MODIFIERS: readonly ClipModifier[] = ['DB', 'HU', 'SD']
const MAX_ASSIGNED_DIVERS = 8
const LETTERS = ['F', 'B', 'M', 'G', 'P'] as const
const SPEEDS = [1, 0.5, 1.5] as const
const CODE_RE = /^(?:0[0-9]{2,3}|[1-4][01][0-9]{1,2}|5[1-4][0-9]{1,2}|6[0-5][0-9]{1,2})[ABCD]$/
const MAX_VIDEO_RETRIES = 3
/** Clips kept downloaded ahead of the one on screen (~3.5 MB each). */
const MEDIA_LOOKAHEAD = 12
const PREVIEW_POLL_MS = 10_000
const VIDEO_STALL_MS = 4500
const MAX_CLIP_SPAN_S = 60
const MOBILE_TRIAGE_QUERY = '(max-width: 959px)'
const PEEK_DELAY_MS = 180
/** Keyboard heights: 1 and 3 are boards; 5, 7 and 0 (10 m) are platforms. Prefix P selects any platform height (P+1, P+3, P+5, P+7, P+0). */
const APPARATUS_KEYS: Record<string, { platform_type: ClipApparatus; height: string }> = {
  1: { platform_type: 'springboard', height: '1m' },
  3: { platform_type: 'springboard', height: '3m' },
  5: { platform_type: 'platform', height: '5m' },
  7: { platform_type: 'platform', height: '7.5m' },
  0: { platform_type: 'platform', height: '10m' },
}
const PLATFORM_KEYS: Record<string, { platform_type: ClipApparatus; height: string }> = {
  1: { platform_type: 'platform', height: '1m' },
  3: { platform_type: 'platform', height: '3m' },
  5: { platform_type: 'platform', height: '5m' },
  7: { platform_type: 'platform', height: '7.5m' },
  0: { platform_type: 'platform', height: '10m' },
}
const COMMAND_KEY = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.userAgent) ? '⌘' : 'Ctrl+'

/** The digit a key stands for on any layout (AZERTY's top row types é, è… without Shift). */
function keyDigit(e: KeyboardEvent): string | null {
  return /^(?:Digit|Numpad)(\d)$/.exec(e.code)?.[1] ?? (/^\d$/.test(e.key) ? e.key : null)
}

function useOnline(): boolean {
  const [online, setOnline] = useState(() => typeof navigator === 'undefined' || navigator.onLine !== false)
  useEffect(() => {
    const update = () => setOnline(navigator.onLine !== false)
    window.addEventListener('online', update)
    window.addEventListener('offline', update)
    return () => {
      window.removeEventListener('online', update)
      window.removeEventListener('offline', update)
    }
  }, [])
  return online
}

function hasPreview(clip: ClipCandidate) {
  return Boolean(clip.preview_url && clip.preview_start_s != null && clip.preview_end_s != null)
}

// Preserve server order within both groups. Only reorder at page boundaries,
// never while a reviewer is watching a clip or editing its details.
function previewsFirst(items: ClipCandidate[]) {
  return items.sort((a, b) => Number(hasPreview(b)) - Number(hasPreview(a)))
}

function useIsMobileTriage(): boolean {
  const [matches, setMatches] = useState(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false
    return window.matchMedia(MOBILE_TRIAGE_QUERY).matches
  })
  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return
    const mq = window.matchMedia(MOBILE_TRIAGE_QUERY)
    const onChange = () => setMatches(mq.matches)
    onChange()
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [])
  return matches
}

type TabKey = 'pending' | 'incomplete' | 'recent'
/** The first required detail still empty; the keyboard always works on it. */
type DetailStep = 'code' | 'apparatus' | 'rating' | 'done'
const JOURNEY_STORAGE_KEY = 'triage.detailsLayout'
const STEPBAR_STORAGE_KEY = 'triage.stepBar'
type RatingSlot = 1 | 2
type Apparatus = { platform_type: ClipApparatus; height: string }
type UndoEntry = {
  candidate: ClipCandidate
  label: string
  previousTab: TabKey
  visibleTab?: TabKey
  originGen: number
  wasIncompleteDraft?: boolean
  /** Local-only pass in self-triage: Undo restores it without a server call. */
  undoPassed?: boolean
  /** Clips sorted without a tap because of this answer; undone with it. */
  sorted?: { id: number; candidate?: ClipCandidate }[]
  /** Undo before they were sent cancels them; after, it takes back only those that landed. */
  sortedState?: { cancelled: boolean; restored: boolean; writes: Map<number, Promise<boolean>>; ops: Map<number, string> }
}

type HeldSort = {
  item: Sorted
  /** The likeness of the clip's own session: the queue may have moved on to another one. */
  data: Likeness
  key: string
  op: string
  candidate?: ClipCandidate
  state: NonNullable<UndoEntry['sortedState']>
  sessionId: number | null
  after: number
  gen: number
}

type Draft = {
  diver_id: number | null
  other_diver_ids: number[]
  assignment_mode: 'solo' | 'multiple' | 'synchro'
  dive_code: string
  height: string
  platform_type: ClipApparatus | null
  firstRating: string | null
  secondRating: string | null
  modifiers: ClipModifier[]
  notes: string
  visibility: 'private' | 'public'
  trimmed_start_s: number
  trimmed_end_s: number
}

const ASSIGNMENT_LOOP_HALF_S = 1
const DETAILS_LOOP_HALF_S = 2

/** Focused playback stays within the trim bounds. A half-width of zero plays the full clip. */
function playbackWindow(
  detection: number | null | undefined,
  start: number,
  end: number,
  halfSeconds: number,
): { start: number; end: number } {
  if (halfSeconds > 0 && detection != null && detection >= start && detection <= end) {
    return { start: Math.max(start, detection - halfSeconds), end: Math.min(end, detection + halfSeconds) }
  }
  return { start, end }
}

function draftFromCandidate(c: ClipCandidate): Draft {
  const synchro = c.sync_partner_id != null
  const phased = !synchro && Boolean(c.phase1_performance && c.phase2_performance)
  return {
    diver_id: c.diver_id,
    other_diver_ids: c.sync_partner_id != null ? [c.sync_partner_id] : [],
    assignment_mode: c.sync_partner_id != null ? 'synchro' : 'solo',
    dive_code: c.dive_code ?? '',
    height: c.height ?? '',
    platform_type: c.platform_type ?? (c.height ? (c.height === '1m' || c.height === '3m' ? 'springboard' : 'platform') : null),
    // Synchro: one letter per diver (primary, then partner). Solo: one letter or two phases.
    firstRating: (phased ? c.phase1_performance : c.performance) ?? null,
    secondRating: (synchro ? c.partner_performance : phased ? c.phase2_performance : null) ?? null,
    modifiers: TRIAGE_MODIFIERS.filter((code) => c.modifiers?.includes(code)),
    notes: c.notes ?? '',
    visibility: c.visibility ?? 'public',
    trimmed_start_s: c.effective_start_s,
    trimmed_end_s: c.effective_end_s,
  }
}

function ratingChanges(
  first: string | null,
  second: string | null,
  synchro = false,
  before?: { first: string | null; second: string | null },
): CandidatePatch {
  // A synchro partner's letter never enters the primary diver's score
  // (docs/SCORING.md); send only the letter that changed so a partner edit
  // never touches the primary diver's own rating or phases.
  if (synchro) {
    const patch: CandidatePatch = {}
    if (!before || first !== before.first) patch.performance = first
    if (!before || second !== before.second) patch.partner_performance = second
    return patch
  }
  return second
    ? { phase1_performance: first, phase2_performance: second }
    : { performance: first, phase1_performance: null, phase2_performance: null }
}

const isSynchroDraft = (draft: Draft) => draft.assignment_mode === 'synchro' && draft.other_diver_ids.length > 0

function detailChanges(draft: Draft, code: string, original?: ClipCandidate): CandidatePatch {
  const patch: CandidatePatch = {}
  if (!original || code !== original.dive_code) patch.dive_code = code || null
  if (!original || draft.height !== original.height || draft.platform_type !== original.platform_type) {
    patch.height = draft.height || null
    patch.platform_type = draft.platform_type
  }
  const notes = draft.notes.trim() || null
  if (!original || notes !== original.notes) patch.notes = notes
  const synchro = isSynchroDraft(draft)
  const originalDraft = original ? draftFromCandidate(original) : null
  if (!originalDraft || draft.firstRating !== originalDraft.firstRating || draft.secondRating !== originalDraft.secondRating) {
    Object.assign(patch, ratingChanges(draft.firstRating, draft.secondRating, synchro, originalDraft
      ? { first: originalDraft.firstRating, second: originalDraft.secondRating }
      : undefined))
  }
  const originalMods = original?.modifiers ?? []
  const modsChanged = draft.modifiers.length !== originalMods.length
    || draft.modifiers.some((code, index) => code !== originalMods[index])
  if (modsChanged) {
    patch.modifiers = draft.modifiers
  }
  return patch
}

function hapticPulse(ms = 12) {
  try {
    if (typeof navigator !== 'undefined' && typeof navigator.vibrate === 'function') {
      navigator.vibrate(ms)
    }
  } catch {
    // Best effort only.
  }
}

function isInteractiveTarget(target: EventTarget | null): {
  isFormControl: boolean
  isCodeInput: boolean
  isInteractive: boolean
} {
  if (!(target instanceof HTMLElement)) {
    return { isFormControl: false, isCodeInput: false, isInteractive: false }
  }
  if (target.isContentEditable) {
    return { isFormControl: true, isCodeInput: false, isInteractive: true }
  }
  const tag = target.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') {
    return {
      isFormControl: true,
      isCodeInput: tag === 'INPUT' && target.dataset.triageCode === 'true',
      isInteractive: true,
    }
  }
  if (
    tag === 'BUTTON' ||
    tag === 'A' ||
    target.closest('button, a, [role="button"], [role="tab"], [role="slider"]') !== null
  ) {
    return { isFormControl: false, isCodeInput: false, isInteractive: true }
  }
  return { isFormControl: false, isCodeInput: false, isInteractive: false }
}

/** Keep a playback window inside the preview's range; the whole preview when they do not meet. */
function clampWindow(window: { start: number; end: number }, range: { start: number; end: number }): { start: number; end: number } {
  const start = Math.max(window.start, range.start)
  const end = Math.min(window.end, range.end)
  return end - start >= 0.5 ? { start, end } : { start: range.start, end: range.end }
}

function withRetryParam(url: string, attempt: number, cycle: string): string {
  if (!cycle) return url
  const sep = url.includes('?') ? '&' : '?'
  return `${url}${sep}r=${attempt}&retry=${cycle}`
}

type RecentCode = { code: string; diverIds: number[] }
type TriageRecents = { divers: TriageDiver[]; codes: RecentCode[] }

function readRecents(storageKey: string | null): TriageRecents {
  try {
    if (storageKey) {
      const stored = JSON.parse(localStorage.getItem(storageKey) ?? 'null')
      if (Array.isArray(stored?.divers) && Array.isArray(stored?.codes)) return stored
    }
  } catch {
    // Triage remains usable when browser storage is unavailable.
  }
  return { divers: [], codes: [] }
}

export default function ClipTriage() {
  const { user } = useAuth()
  const scope = user?.is_admin ? 'admin' : user?.divers
    .filter((item) => item.access_kind === 'OWNER').map((item) => item.diver_id).sort().join(',')
  const recentsKey = user ? `clip-triage-recents:${user.user_id}:${scope}` : null
  return <ClipTriageWorkspace key={recentsKey ?? 'anonymous'} recentsKey={recentsKey} canCreateDiver={Boolean(user?.is_admin)} />
}

function ClipTriageWorkspace({ recentsKey, canCreateDiver }: { recentsKey: string | null; canCreateDiver: boolean }) {
  const { user: reviewer } = useAuth()
  const local = triageLocal(reviewer?.user_id ?? 0)
  const mediaStore = local?.media ?? null
  const mediaStoreRef = useRef(mediaStore)
  mediaStoreRef.current = mediaStore
  const outbox = local?.outbox ?? null
  const outboxRef = useRef(outbox)
  outboxRef.current = outbox
  useStoreVersion(mediaStore)
  useStoreVersion(outbox)
  const { t, i18n } = useTranslation()
  const [search, setSearch] = useSearchParams()
  const rawTab = search.get('tab')
  const tab: TabKey = rawTab === 'incomplete' || rawTab === 'recent' ? rawTab : 'pending'
  const sessionFilter = search.get('session') ? Number(search.get('session')) : null
  const requestedClipId = search.get('clip') ? Number(search.get('clip')) : null
  const editingRecent = tab === 'recent' && requestedClipId != null
  const editingDetails = tab === 'incomplete' || editingRecent
  const diverFilter = tab === 'incomplete' ? Number(search.get('diver')) || null : null
  const chronological = tab === 'incomplete'
  const grouping = search.get('order') === 'chronological' ? 'chronological' : 'diver'
  const groupByDiver = chronological && grouping === 'diver'
  const queueScope = [tab, sessionFilter, requestedClipId, diverFilter, grouping].join(':')
  const [recents, setRecents] = useState(() => readRecents(recentsKey))
  useEffect(() => {
    try {
      if (recentsKey) localStorage.setItem(recentsKey, JSON.stringify(recents))
    } catch {
      // Recents still work for this visit.
    }
  }, [recents, recentsKey])

  const [summary, setSummary] = useState<ClipTriageSummary | null>(null)
  const [reviewPace, setReviewPace] = useState<ReviewPace>({})
  const canManageQueue = summary?.can_manage === true
  const selfTriage = Boolean(summary && !summary.can_manage && summary.self_triage)
  const hasAccess = canManageQueue || selfTriage
  const selfTriageRef = useRef(selfTriage)
  selfTriageRef.current = selfTriage
  const passedIdsRef = useRef<Set<number>>(new Set())
  const [passedCount, setPassedCount] = useState(0)
  useEffect(() => {
    passedIdsRef.current.clear()
    setPassedCount(0)
  }, [sessionFilter])
  useEffect(() => {
    if (!canManageQueue) return
    const controller = new AbortController()
    void getClipTriageReviewPace(controller.signal).then(pace => {
      if (!controller.signal.aborted) setReviewPace(pace)
    }).catch(() => { /* Keep the calibrated fallback. */ })
    return () => controller.abort()
  }, [canManageQueue])
  const [sessionsList, setSessionsList] = useState<ClipTriageSessionSummary[]>([])
  /** Every summary refresh also refreshes per-session counts (the session progress bar reads them). */
  const applySummary = useCallback((sum: ClipTriageSummary) => {
    setSummary(sum)
    setSessionsList((prev) => {
      if (prev.length <= sum.sessions.length) return sum.sessions
      const byId = new Map(sum.sessions.map((s) => [s.session_id, s]))
      return [...sum.sessions, ...prev.filter((s) => !byId.has(s.session_id))]
    })
  }, [])
  const [sessionsHasMore, setSessionsHasMore] = useState(false)
  const [sessionsNextOffset, setSessionsNextOffset] = useState<number | null>(null)
  const [loadingMoreSessions, setLoadingMoreSessions] = useState(false)
  const [items, setItems] = useState<ClipCandidate[]>([])
  const [hasMore, setHasMore] = useState(false)
  const [nextCursor, setNextCursor] = useState<string | null>(null)
  const [loadingMore, setLoadingMore] = useState(false)
  const [divers, setDivers] = useState<TriageDiver[]>([])
  const [loading, setLoading] = useState(true)
  const [loadedQueueScope, setLoadedQueueScope] = useState<string | null>(null)
  const [error, setError] = useState('')

  // Active clip in the fast triage stage (index 0 for pending, or selected clip in incomplete)
  const [activeId, setActiveId] = useState<number | null>(null)
  const [draftState, setDraft] = useState<{ candidateId: number; value: Draft } | null>(null)
  const [saveState, setSaveState] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle')
  const [likeness, setLikeness] = useState<{ key: string; data: Likeness } | null>(null)
  const likenessLocal = useRef(new Map<number, LocalState>())
  const likenessRef = useRef(likeness)
  likenessRef.current = likeness
  const likenessLoaded = useRef<{ key: string | null; at: number }>({ key: null, at: 0 })
  /** Clips sorted on screen whose assignment waits for the answers it rests on to be saved. */
  const heldSorts = useRef(new Map<number, HeldSort>())
  const [likenessTick, setLikenessTick] = useState(0)
  const [expressMode, setExpressMode] = useState(false)
  const [trimOpen, setTrimOpen] = useState(false)
  const [expandedPlayer, setExpandedPlayer] = useState(false)
  const [reviewPanelOpen, setReviewPanelOpen] = useState(false)
  const [ratingSlotOverride, setRatingSlotOverride] = useState<RatingSlot | null>(null)
  // Mobile details as one card at a time (#269). The classic dock stays one tap away.
  const [journeyPref, setJourneyPref] = useState(() => {
    try { return window.localStorage.getItem(JOURNEY_STORAGE_KEY) !== 'classic' } catch { return true }
  })
  const [journeyCardOverride, setJourneyCardOverride] = useState<JourneyCard | null>(null)
  const [journeyLayout, setJourneyLayoutState] = useState<'overlay' | 'docked'>(() => {
    try { return window.localStorage.getItem(STEPBAR_STORAGE_KEY) === 'docked' ? 'docked' : 'overlay' } catch { return 'overlay' }
  })
  const [visualEl, setVisualEl] = useState<HTMLDivElement | null>(null)
  // Same camera across a session: the zoom stays on while moving between clips.
  const videoCoveredBottom = useCallback(() => {
    const stage = visualEl?.closest('.triage-mobile-stage')
    if (!visualEl || !stage) return 0
    const frameBottom = visualEl.getBoundingClientRect().bottom
    const tops = ['.triage-mobile-transport', '.triage-mobile-dock']
      .map((selector) => stage.querySelector(selector)?.getBoundingClientRect().top)
      .filter((top): top is number => top != null && top < frameBottom)
    // A little air so the last row of the picture clears the controls.
    return tops.length ? frameBottom - Math.min(...tops) + 12 : 0
  }, [visualEl])
  const { zoom, reset: resetZoom } = useVideoPinchZoom(visualEl, videoCoveredBottom)
  const codeInputRef = useRef<HTMLInputElement>(null)
  const noteInputRef = useRef<HTMLTextAreaElement>(null)
  const codeErrorId = useId()
  const [showDiverSearch, setShowDiverSearch] = useState(false)
  const [diverEdit, setDiverEdit] = useState<{ clipId: number; target: 'primary' | 'partner' } | null>(null)
  const diverEditButtonRef = useRef<HTMLButtonElement>(null)
  const [pickerSeed, setPickerSeed] = useState('')
  const [typed, setTyped] = useState('')
  const [typedFocus, setTypedFocus] = useState(0)
  const [remoteMatches, setRemoteMatches] = useState<{ query: string; items: TriageDiver[] }>()
  const [apparatusMemory, setApparatusMemory] = useState<{ last: Apparatus | null; byDiver: Record<number, Apparatus> }>(
    { last: null, byDiver: {} },
  )
  const [rotation, setRotation] = useState<Map<number, RotationEntry>>(() => new Map())
  const [peekFull, setPeekFull] = useState(false)
  const peekTimer = useRef<number>()
  // Telemetry: how each clip was decided (see docs/TRIAGE_TELEMETRY.md).
  const lastInputRef = useRef('pointer')
  const clipStatsRef = useRef({ id: 0, shownAt: 0, plays: 0, peeks: 0, letters: 0, ready: false })
  const [showDiverFilter, setShowDiverFilter] = useState(false)
  const [filterDiver, setFilterDiver] = useState<TriageDiver | null>(null)
  const isMobile = useIsMobileTriage()
  const journeyOn = journeyPref && isMobile && tab === 'incomplete' && !editingRecent
  const assignBarOn = journeyPref && isMobile && tab === 'pending' && !showDiverSearch && !reviewPanelOpen
  // Nearly every mobile assignment is one tap on a diver: the bar starts in express mode.
  const expressDefaultedRef = useRef(false)
  useEffect(() => {
    if (!assignBarOn || expressDefaultedRef.current) return
    expressDefaultedRef.current = true
    setExpressMode(true)
  }, [assignBarOn])
  const [triagedByTab, setTriagedByTab] = useState<{ pending: number; incomplete: number }>({ pending: 0, incomplete: 0 })
  const [deferredDraftsInPass, setDeferredDraftsInPass] = useState(0)
  // Exact queue size for the loaded scope, and how many clips were already done then.
  const [scopeTotal, setScopeTotal] = useState<{ tab: string; value: number; doneBase: number } | null>(null)
  const triagedRef = useRef(triagedByTab)
  triagedRef.current = triagedByTab
  const [platformPrefix, setPlatformPrefix] = useState(false)
  const [flash, setFlash] = useState<{ tone: 'kept' | 'rejected' | 'skipped'; label: string } | null>(null)
  const [undoEntry, setUndoEntry] = useState<UndoEntry | null>(null)
  const [pendingQueueActions, setPendingQueueActions] = useState(0)

  // Looping segment player state (reuses one <video> across clips of the same session video)
  const videoRef = useRef<HTMLVideoElement | null>(null)
  const loadedMedia = useRef<{ element: HTMLVideoElement; clip: string }>()
  const pausedClip = useRef<number | null>(null)
  const blockedVideo = useRef<HTMLVideoElement | null>(null)
  const playRequest = useRef(0)
  const retrySequence = useRef(0)
  const previewRefresh = useRef<AbortController | null>(null)
  const mobileDockRef = useRef<HTMLDivElement | null>(null)
  const reviewControlsRef = useRef<HTMLDivElement>(null)
  const diverStripRef = useRef<HTMLDivElement | null>(null)
  const [playing, setPlaying] = useState(false)
  /** Why a loaded clip is not moving: the reviewer paused it, or the browser refused autoplay. */
  const [halted, setHalted] = useState<'user' | 'blocked' | null>(null)
  const online = useOnline()
  // Re-check how long decisions have waited while any are queued.
  const [, setClock] = useState(0)
  const hasWaiting = (outbox?.pending().length ?? 0) > 0
  useEffect(() => {
    if (!hasWaiting) return
    const timer = window.setInterval(() => setClock((value) => value + 1), 1_000)
    return () => window.clearInterval(timer)
  }, [hasWaiting])
  const [buffering, setBuffering] = useState(false)
  /** The clip whose session original the reviewer chose to stream on a phone. */
  const [originalOptIn, setOriginalOptIn] = useState<number | null>(null)
  const [muted, setMuted] = useState(true)
  const [speedIdx, setSpeedIdx] = useState(0)
  const [currentTime, setCurrentTime] = useState(0)
  const [recovery, setRecovery] = useState<{ clip: string; attempt: number; cycle: string; failed?: boolean }>()

  // Serialization & buffered patch refs (per-candidate timers + queue prevent race/loss)
  const autosaveTimersRef = useRef<Map<number, number>>(new Map())
  const flashTimer = useRef<number | null>(null)
  const undoTimer = useRef<number | null>(null)
  const pendingPatchesRef = useRef<Map<number, CandidatePatch>>(new Map())
  const candidateChainsRef = useRef<Map<number, Promise<unknown>>>(new Map())
  const inFlightRemovedRef = useRef<Set<number>>(new Set())
  const automaticTabRef = useRef<TabKey | null>(null)
  const navigationIntent = useRef(0)
  const trimDirtyRef = useRef<Set<number>>(new Set())
  const itemsRef = useRef<ClipCandidate[]>([])
  const draftRef = useRef<Draft | null>(null)
  const activeIdRef = useRef<number | null>(null)
  const loadingMoreRef = useRef(false)
  const loadMoreControllerRef = useRef<AbortController | null>(null)
  const mountedRef = useRef(true)
  const generation = useRef(0)
  const tabRef = useRef<TabKey>(tab)

  itemsRef.current = items
  tabRef.current = tab

  const active = useMemo(() => {
    if (!items.length) return null
    if (activeId != null) {
      const found = items.find((item) => item.id === activeId)
      if (found) return found
    }
    return tab === 'recent' ? null : items[0]
  }, [items, activeId, tab])

  activeIdRef.current = active?.id ?? null
  const singleOwnDiver = selfTriage && divers.length <= 1
  const editingPublished = editingRecent && active?.dive_id != null
  const canEditDiver = tab === 'incomplete' && active?.diver_id != null && active.dive_id == null && !singleOwnDiver
  const diverEditTarget = canEditDiver && diverEdit?.clipId === active?.id ? diverEdit?.target : undefined
  const closeDiverEdit = () => {
    setDiverEdit(null)
    diverEditButtonRef.current?.focus({ preventScroll: true })
  }

  // The draft trails `active` by one render after a clip switch; only trust it
  // once it belongs to the active clip, else the source would flip twice.
  const ownDraft = draftState && draftState.candidateId === active?.id ? draftState.value : null
  const draft = ownDraft ?? (active ? draftFromCandidate(active) : null)
  draftRef.current = draft
  const defaultLoopHalf = editingDetails ? DETAILS_LOOP_HALF_S : ASSIGNMENT_LOOP_HALF_S
  const loopHalf = ownDraft && (trimOpen || expandedPlayer || peekFull) ? 0 : defaultLoopHalf
  const requestedLoop = draft
    ? playbackWindow(active?.detection_s, draft.trimmed_start_s, draft.trimmed_end_s, loopHalf)
    : null

  // ---- Local-first playback -------------------------------------------------
  // Download local previews ahead of playback. The session
  // original is only streamed for the active clip, never prefetched.
  const activePosition = active ? items.indexOf(active) : -1
  const upcoming = active && tab !== 'recent'
    ? [...items.slice(activePosition + 1), ...items.slice(0, Math.max(0, activePosition))].slice(0, MEDIA_LOOKAHEAD)
    : []
  const wantedMedia = [active?.preview_url, ...upcoming.map((item) => item.preview_url)].filter((url): url is string => Boolean(url))
  useWantedMedia(mediaStore, wantedMedia)
  const activeEntry = mediaStore?.get(active?.preview_url)
  const previewRange = active?.preview_url && active.preview_start_s != null && active.preview_end_s != null
    ? { start: active.preview_start_s, end: active.preview_end_s }
    : null
  const previewCovers = Boolean(previewRange && requestedLoop
    && requestedLoop.start >= previewRange.start - 0.05 && requestedLoop.end <= previewRange.end + 0.05)
  // Keep a session recording mounted while a newly announced preview downloads.
  const [streamingId, setStreamingId] = useState<number | null>(null)
  const downloading = !activeEntry || activeEntry.status === 'queued' || activeEntry.status === 'loading'
  const needsOriginal = Boolean(active && (!previewRange || activeEntry?.status === 'missing'
    || (!previewCovers && !isMobile) || (streamingId === active.id && downloading)))
  // A stale URL gets a short chance to resolve to a replacement. A clip
  // with no preview at all can seek directly in the session recording.
  const missingPreviewUrl = activeEntry?.status === 'missing' ? active?.preview_url : null
  const [expiredUrl, setExpiredUrl] = useState<string | null>(null)
  useEffect(() => {
    setExpiredUrl(null)
    if (!missingPreviewUrl || !isMobile) return
    const timer = window.setTimeout(() => setExpiredUrl(missingPreviewUrl), 800)
    return () => window.clearTimeout(timer)
  }, [missingPreviewUrl, isMobile])
  const originalAllowed = !isMobile || (active != null && originalOptIn === active.id)
    || (online && canPrefetch() && (!missingPreviewUrl || expiredUrl === missingPreviewUrl))
  // A phone keeps to the preview's window rather than streaming the original.
  const loop = requestedLoop && previewRange && !needsOriginal ? clampWindow(requestedLoop, previewRange) : requestedLoop
  const loopStart = loop?.start ?? null
  const loopEnd = loop?.end ?? null
  const source: { url: string; offset: number; key: string; local: boolean } | null = !active || !loop ? null
    : needsOriginal
      ? (originalAllowed ? { url: active.video_play_url, offset: 0, key: `video:${active.session_video_id}`, local: false } : null)
      : activeEntry?.status === 'ready' && activeEntry.objectUrl
        ? { url: activeEntry.objectUrl, offset: previewRange!.start, key: `local:${active.preview_url}`, local: true }
        : activeEntry?.status === 'failed' || activeEntry?.status === 'remote'
          // The download keeps failing while online, or the preview lives in remote storage: stream it.
          ? { url: active.preview_url!, offset: previewRange!.start, key: `preview:${active.id}`, local: false }
          : null
  const originalId = source && needsOriginal && active ? active.id : null
  useEffect(() => { setStreamingId(originalId) }, [originalId])
  const recoveryKey = active && source ? `${active.id}:${source.key}` : ''
  const currentRecovery = recovery?.clip === recoveryKey ? recovery : undefined
  const videoRetry = currentRecovery?.attempt ?? 0
  const unplayable = Boolean(currentRecovery?.failed)
  const sourceKey = source?.key ?? null
  const sourceOffset = source?.offset ?? 0
  const offsetRef = useRef(0)
  offsetRef.current = sourceOffset

  // Local media restarts by remounting the element; only a streamed source needs a fresh URL.
  const activeMediaUrl = source ? (source.local ? source.url : withRetryParam(source.url, videoRetry, currentRecovery?.cycle ?? '')) : undefined
  const activeMediaKey = activeMediaUrl && sourceKey
    ? JSON.stringify([sourceKey, source?.local && currentRecovery ? `${activeMediaUrl}#${videoRetry}-${currentRecovery.cycle}` : activeMediaUrl])
    : null
  // The next clips sit decoded in standby elements so a decision swaps to a moving picture.
  const [startedRemote, setStartedRemote] = useState<string | null>(null)
  const canWarmRemote = source?.local || (activeMediaKey != null && startedRemote === activeMediaKey)
  const standbys = upcoming.slice(0, 2).flatMap((candidate, index) => {
    const entry = mediaStore?.get(candidate.preview_url)
    if (candidate.preview_start_s == null || candidate.preview_end_s == null) return []
    // A redirected preview cannot be read into a Blob. While the active
    // clip plays locally or a remote preview has started, warm one more.
    const remote = index === 0 && canWarmRemote && entry?.status === 'remote' && canPrefetch()
    const url = remote ? candidate.preview_url : entry?.status === 'ready' ? entry.objectUrl : null
    if (!url) return []
    const range = { start: candidate.preview_start_s, end: candidate.preview_end_s }
    const window = clampWindow(playbackWindow(candidate.detection_s, candidate.effective_start_s, candidate.effective_end_s, defaultLoopHalf), range)
    return [{
      key: JSON.stringify([remote ? `preview:${candidate.id}` : `local:${candidate.preview_url}`, url]),
      url,
      poster: candidate.video_poster_url,
      start: Math.max(0, window.start - range.start),
    }]
  })
  const readyAhead = upcoming.filter((candidate) => mediaStore?.get(candidate.preview_url)?.status === 'ready').length
  const mediaWait: { kind: 'loading' | 'offline' | 'original'; percent: number | null; missing?: boolean } | null = !active || source ? null
    : needsOriginal
      ? { kind: 'original', percent: null, missing: Boolean(previewRange) }
      : {
        kind: activeEntry?.waiting ? 'offline' : 'loading',
        percent: activeEntry?.total ? Math.min(99, Math.floor((100 * activeEntry.loaded) / activeEntry.total)) : null,
      }

  const enqueueCandidateOp = useCallback(<T,>(candidateId: number, op: () => Promise<T>): Promise<T> => {
    const prev = candidateChainsRef.current.get(candidateId) ?? Promise.resolve()
    const next = prev.catch(() => undefined).then(op)
    const settled = next.then(
      () => undefined,
      () => undefined,
    ).finally(() => {
      if (candidateChainsRef.current.get(candidateId) === settled) {
        candidateChainsRef.current.delete(candidateId)
      }
    })
    candidateChainsRef.current.set(candidateId, settled)
    return next
  }, [])

  /**
   * Every queue decision and field edit goes through the outbox: it is kept
   * across reloads and retried until the server has it. The chain entry lets
   * a tab switch wait briefly for it.
   */
  const queuePatch = useCallback((candidateId: number, patch: CandidatePatch, kind: OutboxKind): Promise<ClipCandidate> => {
    if (!outbox) return enqueueCandidateOp(candidateId, () => patchClipCandidate(candidateId, patch))
    const promise = outbox.send(candidateId, patch, kind)
    const settled = promise.then(() => undefined, () => undefined)
    candidateChainsRef.current.set(candidateId, settled)
    void settled.finally(() => {
      if (candidateChainsRef.current.get(candidateId) === settled) candidateChainsRef.current.delete(candidateId)
    })
    return promise
  }, [outbox, enqueueCandidateOp])

  const clearCandidateTimer = useCallback((candidateId?: number) => {
    if (candidateId != null) {
      const tid = autosaveTimersRef.current.get(candidateId)
      if (tid != null) {
        window.clearTimeout(tid)
        autosaveTimersRef.current.delete(candidateId)
      }
    } else {
      for (const tid of autosaveTimersRef.current.values()) {
        window.clearTimeout(tid)
      }
      autosaveTimersRef.current.clear()
    }
  }, [])

  const flushAutosave = useCallback((candidateId?: number) => {
    clearCandidateTimer(candidateId)
    const targetIds =
      candidateId != null
        ? (pendingPatchesRef.current.has(candidateId) ? [candidateId] : [])
        : [...pendingPatchesRef.current.keys()]

    for (const id of targetIds) {
      const buffered = pendingPatchesRef.current.get(id)
      pendingPatchesRef.current.delete(id)
      if (!buffered || Object.keys(buffered).length === 0) continue
      if (mountedRef.current) setSaveState('saving')
      void queuePatch(id, buffered, 'autosave').then((updated) => {
        if (!mountedRef.current) return
        setItems((prev) => prev.map((it) => (it.id === updated.id ? updated : it)))
        if (activeIdRef.current === id) setSaveState('saved')
      }).catch(() => {
        if (mountedRef.current && activeIdRef.current === id) setSaveState('error')
      })
    }
  }, [clearCandidateTimer, queuePatch])

  // Flush any buffered edits & clear timers on unmount (never drop edits within 420ms of navigation)
  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      loadMoreControllerRef.current?.abort()
      flushAutosave()
      if (flashTimer.current) window.clearTimeout(flashTimer.current)
      if (undoTimer.current) window.clearTimeout(undoTimer.current)
    }
  }, [flushAutosave])

  const clearUndo = useCallback(() => {
    if (undoTimer.current) {
      window.clearTimeout(undoTimer.current)
      undoTimer.current = null
    }
    setUndoEntry(null)
  }, [])

  const setQueueActionPending = useCallback((id: number, pending: boolean) => {
    const actions = inFlightRemovedRef.current
    if (pending) {
      actions.add(id)
      setError('')
    } else {
      actions.delete(id)
    }
    if (mountedRef.current) setPendingQueueActions((count) => count + (pending ? 1 : -1))
  }, [])

  const loadQueue = useCallback(async (signal?: AbortSignal) => {
    const gen = ++generation.current
    loadMoreControllerRef.current?.abort()
    loadMoreControllerRef.current = null
    loadingMoreRef.current = false
    setLoadingMore(false)
    if (automaticTabRef.current === tab) {
      setUndoEntry((entry) => entry ? { ...entry, visibleTab: tab, originGen: gen } : null)
    } else {
      clearUndo()
    }
    automaticTabRef.current = null
    setLoading(true)
    setLoadedQueueScope(null)
    setItems([])
    setActiveId(null)
    setDraft(null)
    setHasMore(false)
    setNextCursor(null)
    setError('')
    try {
      const candidates = () => listClipTriageCandidates({
        tab, session_id: sessionFilter, diver_id: diverFilter, chronological, group_by_diver: groupByDiver, limit: 50,
      }, signal)
      const loadSummary = () => getClipTriageSummary(signal, sessionFilter)
      const [sum, list] = await Promise.all([
        sessionFilter == null ? takeIntentData('triage:summary', loadSummary) : loadSummary(),
        tab === 'pending' && sessionFilter == null && requestedClipId == null
          ? takeIntentData('triage:pending', candidates) : candidates(),
      ])
      if (signal?.aborted || gen !== generation.current) return
      const isSelf = Boolean(!sum.can_manage && sum.self_triage)
      selfTriageRef.current = isSelf
      // Decisions still waiting in the outbox already took these clips out of the queue.
      const decided = outboxRef.current?.decidedIds() ?? new Set<number>()
      let nextItems = (
        tab === 'pending'
          ? list.items.filter((item) => isSelf ? !passedIdsRef.current.has(item.id) : !item.skipped_at)
          : list.items
      ).filter((item) => !decided.has(item.id))
      if (tab === 'pending' && window.matchMedia?.(MOBILE_TRIAGE_QUERY).matches) previewsFirst(nextItems)
      let initialActive = tab === 'recent' ? null : nextItems[0]?.id ?? null
      if (editingRecent) {
        const direct = await getClipTriageCandidate(requestedClipId, signal)
        if (signal?.aborted || gen !== generation.current) return
        if (direct.triage_status !== 'kept' || direct.diver_id == null
          || (sessionFilter != null && direct.session_id !== sessionFilter)
          || (direct.dive_id != null && !direct.can_edit_published_details)) {
          setError(t('clipTriage.editUnavailable'))
          return
        }
        nextItems = [direct]
        initialActive = direct.id
      } else if (requestedClipId != null && diverFilter == null) {
        const match = nextItems.find((it) => it.id === requestedClipId)
        if (match) {
          initialActive = match.id
        } else {
          // Fetch requested candidate directly if beyond page 1 or awaiting confirmation
          try {
            const direct = await getClipTriageCandidate(requestedClipId, signal)
            if (signal?.aborted || gen !== generation.current) return
            const belongs = tab === 'pending'
              ? direct.triage_status === 'pending' && (isSelf ? Boolean(direct.skipped_at) : !direct.skipped_at)
              : direct.dive_id == null && direct.triage_status === 'kept' && direct.diver_id != null
            if (belongs && (sessionFilter == null || direct.session_id === sessionFilter)) {
              nextItems = [direct, ...nextItems]
              initialActive = direct.id
            }
          } catch {
            // Continue with the first playable clip if the requested clip is unavailable.
          }
        }
      }
      applySummary(sum)
      const doneBase = tab === 'pending' ? triagedRef.current.pending : tab === 'incomplete' ? triagedRef.current.incomplete : 0
      setScopeTotal(!editingRecent && typeof list.total === 'number' ? { tab, value: list.total, doneBase } : null)
      setSessionsHasMore(Boolean(sum.sessions_has_more))
      setSessionsNextOffset(sum.sessions_next_offset ?? null)
      setItems(nextItems)
      setHasMore(!editingRecent && Boolean(list.has_more && list.next_cursor))
      setNextCursor(list.next_cursor ?? null)
      setDivers(list.divers)
      setRotation(new Map((list.rotation ?? []).map((entry) => [entry.id, entry])))
      setActiveId(initialActive)
      setLoadedQueueScope(queueScope)
    } catch (err) {
      if (signal?.aborted || (err as { name?: string })?.name === 'AbortError') return
      if (gen === generation.current) setError(t(editingRecent ? 'clipTriage.editUnavailable' : 'clipTriage.loadError'))
    } finally {
      if (!signal?.aborted && gen === generation.current) setLoading(false)
    }
  }, [tab, sessionFilter, requestedClipId, editingRecent, diverFilter, chronological, groupByDiver, queueScope, clearUndo, t])

  useEffect(() => {
    const controller = new AbortController()
    void loadQueue(controller.signal)
    return () => controller.abort()
  }, [loadQueue])

  const loadMoreItems = useCallback(async () => {
    if (!hasMore || !nextCursor || loadingMoreRef.current) return
    const gen = generation.current
    loadMoreControllerRef.current?.abort()
    const controller = new AbortController()
    loadMoreControllerRef.current = controller
    loadingMoreRef.current = true
    setLoadingMore(true)
    try {
      let cur: string | null = nextCursor
      let lastHasMore = false
      const collected: ClipCandidate[] = []
      const seen = new Set([...itemsRef.current.map((it) => it.id), ...inFlightRemovedRef.current, ...(outboxRef.current?.decidedIds() ?? [])])

      // Advance across empty pages while retaining a bound on duplicate-page requests.
      for (let hop = 0; hop < 5 && cur; hop += 1) {
        const list = await listClipTriageCandidates(
          {
            tab,
            session_id: sessionFilter,
            diver_id: diverFilter,
            chronological,
            group_by_diver: groupByDiver,
            limit: 50,
            cursor: cur,
          },
          controller.signal,
        )
        if (!mountedRef.current || controller.signal.aborted || gen !== generation.current) return
        if (list.rotation?.length) {
          setRotation((previous) => {
            const next = new Map(previous)
            for (const entry of list.rotation ?? []) if (!next.has(entry.id)) next.set(entry.id, entry)
            return next
          })
        }
        for (const it of list.items) {
          const eligible = tab !== 'pending' || (selfTriageRef.current ? !passedIdsRef.current.has(it.id) : !it.skipped_at)
          if (!seen.has(it.id) && eligible) {
            seen.add(it.id)
            collected.push(it)
          }
        }
        const nextCur = list.next_cursor ?? null
        lastHasMore = Boolean(list.has_more && nextCur && nextCur !== cur)
        cur = lastHasMore ? nextCur : null
        if (collected.length > 0 || !lastHasMore) break
      }

      if (!mountedRef.current || controller.signal.aborted || gen !== generation.current) return
      if (collected.length > 0) {
        setItems((prev) => {
          const prevSeen = new Set([...prev.map((it) => it.id), ...inFlightRemovedRef.current])
          const fresh = collected.filter((it) => !prevSeen.has(it.id))
          const merged = [...prev, ...fresh]
          if (tab !== 'pending' || !window.matchMedia?.(MOBILE_TRIAGE_QUERY).matches) return merged
          const current = merged.find((item) => item.id === activeIdRef.current)
          if (!current) return previewsFirst(merged)
          return [current, ...previewsFirst(merged.filter((item) => item !== current))]
        })
      }
      setHasMore(lastHasMore)
      setNextCursor(cur)
    } catch (err) {
      if (controller.signal.aborted || (err as { name?: string })?.name === 'AbortError') return
      if (mountedRef.current && gen === generation.current) setError(t('clipTriage.loadError'))
    } finally {
      if (loadMoreControllerRef.current === controller) {
        loadMoreControllerRef.current = null
      }
      if (gen === generation.current) {
        loadingMoreRef.current = false
        if (mountedRef.current) setLoadingMore(false)
      }
    }
  }, [hasMore, nextCursor, tab, sessionFilter, diverFilter, chronological, groupByDiver, t])

  // Keep the next page ready as either review queue approaches its end.
  useEffect(() => {
    if (tab !== 'recent' && !loading && hasMore && items.length <= MEDIA_LOOKAHEAD + 4) {
      void loadMoreItems()
    }
  }, [tab, loading, hasMore, items.length, loadMoreItems])

  const telemetryRef = useRef({ active, tab, isMobile, expressMode })
  telemetryRef.current = { active, tab, isMobile, expressMode }
  const logTriage = useCallback((event: string, data: Record<string, unknown> = {}) => {
    if (selfTriageRef.current) return
    const { active: clip, tab: currentTab, isMobile: mobile } = telemetryRef.current
    const stats = clipStatsRef.current
    triageTelemetry.track(event, {
      candidate_id: clip?.id ?? null,
      session_id: clip?.session_id ?? null,
      data: {
        tab: currentTab,
        mobile,
        input: lastInputRef.current,
        ms: stats.id === clip?.id && stats.shownAt ? Math.round(performance.now() - stats.shownAt) : null,
        ...data,
      },
    })
  }, [])
  const playbackIdentity = JSON.stringify([recoveryKey, activeMediaKey])
  const activePlayback = useRef(playbackIdentity)
  activePlayback.current = playbackIdentity

  const recoverVideo = useCallback((element: HTMLVideoElement, reason: 'media_error' | 'stall' | 'play_rejected') => {
    if (!recoveryKey || unplayable || element !== videoRef.current || activePlayback.current !== playbackIdentity) return
    logTriage('playback_failure', {
      reason, attempt: videoRetry, source: source?.local ? 'local' : sourceKey?.startsWith('preview:') ? 'preview' : 'original',
      media_error: element.error?.code ?? null, ready_state: element.readyState, seeking: element.seeking,
    })
    setPlaying(false)
    const cycle = currentRecovery?.cycle ?? `${Date.now()}-${++retrySequence.current}`
    setRecovery((previous) => {
      // An error and the watchdog can report the same attempt.
      if (previous?.clip === recoveryKey && (previous.cycle !== cycle || previous.attempt !== videoRetry || previous.failed)) return previous
      return videoRetry < MAX_VIDEO_RETRIES
        ? { clip: recoveryKey, attempt: videoRetry + 1, cycle }
        : { clip: recoveryKey, attempt: videoRetry, cycle, failed: true }
    })
  }, [recoveryKey, unplayable, playbackIdentity, videoRetry, source?.local, sourceKey, currentRecovery?.cycle, logTriage])

  const recoverCurrentVideo = useRef(recoverVideo)
  recoverCurrentVideo.current = recoverVideo

  const playVideo = useCallback((element: HTMLVideoElement, identity = playbackIdentity) => {
    if (element !== videoRef.current || activePlayback.current !== identity) return
    const request = ++playRequest.current
    blockedVideo.current = null
    void element.play().catch((error: unknown) => {
      if (element !== videoRef.current || activePlayback.current !== identity || request !== playRequest.current) return
      const name = (error as { name?: string })?.name
      if (name === 'AbortError') return
      setPlaying(false)
      if (name === 'NotAllowedError') {
        blockedVideo.current = element
        setHalted('blocked')
        logTriage('playback_failure', { reason: 'autoplay_blocked' })
      } else {
        recoverCurrentVideo.current(element, 'play_rejected')
      }
    })
  }, [playbackIdentity, logTriage])

  const activeCandidateId = active?.id ?? null
  const activePreviewUrl = active?.preview_url
  const initializeVideo = useCallback((element: HTMLVideoElement) => {
    if (element !== videoRef.current || loopStart == null || unplayable || activePlayback.current !== playbackIdentity) return
    if (loadedMedia.current?.element === element && loadedMedia.current.clip === playbackIdentity) return
    loadedMedia.current = { element, clip: playbackIdentity }
    const start = Math.max(0, loopStart - sourceOffset)
    if (Math.abs(element.currentTime - start) > 0.01) element.currentTime = start
    element.playbackRate = SPEEDS[speedIdx]
    if (pausedClip.current !== activeCandidateId && element.paused) playVideo(element)
  }, [loopStart, unplayable, playbackIdentity, sourceOffset, speedIdx, activeCandidateId, playVideo])

  useEffect(() => {
    setRecovery((previous) => previous?.clip === recoveryKey ? previous : undefined)
  }, [recoveryKey])

  useEffect(() => () => previewRefresh.current?.abort(), [activeCandidateId])

  /** Take the server's current preview for a clip; its URL and seconds always travel together. */
  const adoptPreview = useCallback((clip: ClipCandidate) => {
    setItems((previous) => previous.map((item) => item.id === clip.id ? {
      ...item,
      preview_url: clip.preview_url,
      preview_start_s: clip.preview_start_s,
      preview_end_s: clip.preview_end_s,
    } : item))
  }, [])

  // The list can outlive a render batch. Refresh just the missing media
  // fields, including clips ahead, without overwriting local edits or order.
  const pendingPreviewIds = active && tab !== 'recent'
    ? [active, ...upcoming].filter((clip) => !hasPreview(clip)).map((clip) => clip.id).join(',')
    : ''
  useEffect(() => {
    if (!pendingPreviewIds || !online) return
    const ids = pendingPreviewIds.split(',').map(Number)
    const controller = new AbortController()
    const { signal } = controller
    // Spend the first short poll only on a visible missing clip. Background
    // refreshes and long waits back off to avoid sustained traffic.
    let delay = activeCandidateId != null && ids.includes(activeCandidateId) ? 600 : 2_000
    let timer: number
    const poll = async () => {
      try {
        if (document.hidden) return
        const ready = await readyTriagePreviews(ids, signal)
        if (signal.aborted || !ready.length) return
        const byId = new Map(ready.map((clip) => [clip.id, clip]))
        setItems((previous) => previous.map((item) => {
          const preview = byId.get(item.id)
          if (!preview || hasPreview(item)) return item
          return { ...item, preview_url: preview.preview_url,
            preview_start_s: preview.preview_start_s, preview_end_s: preview.preview_end_s }
        }))
      } catch (error) {
        // A rolling deployment may still route to the previous API.
        if (!signal.aborted && (error as { response?: { status?: number } }).response?.status === 404
          && activeCandidateId != null && ids.includes(activeCandidateId)) {
          const clip = await getClipTriageCandidate(activeCandidateId, signal).catch(() => null)
          if (!signal.aborted && clip?.preview_url) adoptPreview(clip)
        }
      } finally {
        delay = Math.min(delay * 2, PREVIEW_POLL_MS)
        if (!signal.aborted) timer = window.setTimeout(poll, delay)
      }
    }
    timer = window.setTimeout(poll, delay)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [pendingPreviewIds, online, activeCandidateId, adoptPreview])

  // A preview URL names one window and rendition; the server drops it once the
  // clip is retrimmed elsewhere or re-rendered. Ask once per URL for the
  // current one before falling back to the session recording.
  const checkedMissingPreviews = useRef(new Set<string>())
  useEffect(() => {
    if (activeCandidateId == null || !missingPreviewUrl || checkedMissingPreviews.current.has(missingPreviewUrl)) return
    checkedMissingPreviews.current.add(missingPreviewUrl)
    const controller = new AbortController()
    let settled = false
    void getClipTriageCandidate(activeCandidateId, controller.signal).then((clip) => {
      settled = true
      if (!controller.signal.aborted && clip.preview_url !== missingPreviewUrl) adoptPreview(clip)
    }).catch(() => {
      settled = true
      // Offline: try again the next time this clip comes up.
      checkedMissingPreviews.current.delete(missingPreviewUrl)
    })
    return () => {
      controller.abort()
      if (!settled) checkedMissingPreviews.current.delete(missingPreviewUrl)
    }
  }, [activeCandidateId, missingPreviewUrl, adoptPreview])

  const retryVideo = useCallback(() => {
    if (activeCandidateId == null) return
    logTriage('playback_retry', { attempt: videoRetry })
    pausedClip.current = null
    setHalted(null)
    if (activePreviewUrl && (activeEntry?.status === 'failed' || activeEntry?.status === 'missing')) mediaStore?.retry(activePreviewUrl)
    if (!recoveryKey) return
    const cycle = `${Date.now()}-${++retrySequence.current}`
    // WebKit requires play() on the new element within the user's tap.
    flushSync(() => {
      setPlaying(false)
      setRecovery({ clip: recoveryKey, attempt: 0, cycle })
    })
    const element = videoRef.current
    if (element && loopStart != null) {
      element.currentTime = Math.max(0, loopStart - sourceOffset)
      playVideo(element, activePlayback.current)
    }
    previewRefresh.current?.abort()
    if (!activePreviewUrl) {
      // The worker may have finished the preview since the queue page loaded.
      const controller = new AbortController()
      previewRefresh.current = controller
      void getClipTriageCandidate(activeCandidateId, controller.signal).then((clip) => {
        if (controller.signal.aborted || activeIdRef.current !== activeCandidateId || !clip.preview_url) return
        const video = videoRef.current
        if (video && !video.paused && !video.seeking && video.readyState >= 3) return
        adoptPreview(clip)
      }).catch(() => {
        // The fresh media request is already in flight.
      })
    }
  }, [recoveryKey, activeCandidateId, videoRetry, logTriage, loopStart, sourceOffset, playVideo, activePreviewUrl, activeEntry?.status, mediaStore, adoptPreview])

  /**
   * A tap means what it shows: pause what is moving (or buffering), play what
   * is paused. It never restarts a download; only a failed clip retries.
   */
  const togglePlayPause = useCallback(() => {
    const element = videoRef.current
    if (!element) return
    if (unplayable || element.error) {
      retryVideo()
    } else if (!halted && !element.paused) {
      pausedClip.current = activeCandidateId
      ++playRequest.current
      element.pause()
      setPlaying(false)
      setHalted('user')
    } else {
      pausedClip.current = null
      setHalted(null)
      logTriage('playback_play', { attempt: videoRetry })
      playVideo(element)
    }
  }, [unplayable, halted, retryVideo, activeCandidateId, playVideo, logTriage, videoRetry])

  // Sync draft whenever active clip changes
  useEffect(() => {
    setShowDiverSearch(false)
    setDiverEdit(null)
    setTyped('')
    setTrimOpen(false)
    setExpandedPlayer(false)
    setReviewPanelOpen(false)
    setRatingSlotOverride(null)
    if (mobileDockRef.current) mobileDockRef.current.scrollTop = 0
    if (diverStripRef.current) diverStripRef.current.scrollLeft = 0
    if (!active) {
      setDraft(null)
      setSaveState('idle')
      return
    }
    setDraft({ candidateId: active.id, value: draftFromCandidate(active) })
    setSaveState('idle')
    const initial = playbackWindow(
      active.detection_s,
      active.effective_start_s,
      active.effective_end_s,
      defaultLoopHalf,
    ).start
    setCurrentTime(initial)
    pausedClip.current = null
    blockedVideo.current = null
    setHalted(null)
    setBuffering(false)
  }, [activeCandidateId]) // eslint-disable-line react-hooks/exhaustive-deps

  // Segment loop enforcement + black-frame detection with live recovery
  useEffect(() => {
    const el = videoRef.current
    if (!el || loopStart == null || loopEnd == null || unplayable) return
    if (el.error) {
      recoverVideo(el, 'media_error')
      return
    }
    if (loadedMedia.current?.clip !== playbackIdentity || loadedMedia.current.element !== el) setPlaying(false)
    if (el.readyState >= 1) initializeVideo(el)
    const start = loopStart
    const end = loopEnd
    let stallTimer: number | undefined
    let frameRequest: number | undefined
    const usesFrameCallbacks = typeof el.requestVideoFrameCallback === 'function'
    let lastTime = el.currentTime
    const clearStall = () => {
      window.clearTimeout(stallTimer)
      stallTimer = undefined
    }
    const isCurrentPlayback = () => el === videoRef.current && activePlayback.current === playbackIdentity
    const expectsPlayback = () => isCurrentPlayback() && !document.hidden
      && pausedClip.current !== activeCandidateId && blockedVideo.current !== el
    const watchForStall = () => {
      if (stallTimer != null || !expectsPlayback()) return
      stallTimer = window.setTimeout(() => {
        stallTimer = undefined
        // A native pause can be the symptom of a stalled seek or an interrupted player.
        if (expectsPlayback()) recoverVideo(el, 'stall')
      }, VIDEO_STALL_MS)
    }
    el.playbackRate = SPEEDS[speedIdx]
    const sourceTime = el.currentTime + offsetRef.current
    if (el.readyState >= 1 && loadedMedia.current?.element === el && loadedMedia.current.clip === playbackIdentity && (sourceTime < start - 0.05 || sourceTime >= end)) {
      el.currentTime = loopRestartTime(el, start - offsetRef.current)
      setCurrentTime(start)
    }
    const onTimeUpdate = () => {
      if (!isCurrentPlayback() || el.seeking || loadedMedia.current?.element !== el || loadedMedia.current.clip !== playbackIdentity) return
      const now = el.currentTime + offsetRef.current
      setCurrentTime(now)
      if (now >= end || now < start - 0.5) {
        el.currentTime = loopRestartTime(el, start - offsetRef.current)
        watchForStall()
        return
      }
      if (!usesFrameCallbacks && el.readyState >= 2 && el.currentTime !== lastTime && framesRendered(el)) {
        clearStall()
        watchForStall()
      }
      lastTime = el.currentTime
    }
    const frameStep = frameStepTracker()
    const onVideoFrame: VideoFrameRequestCallback = (_, { mediaTime }) => {
      if (!isCurrentPlayback()) return
      const step = frameStep(mediaTime)
      noteVideoFrame(el, mediaTime)
      if (loadedMedia.current?.element === el && loadedMedia.current.clip === playbackIdentity && !el.seeking) {
        const now = mediaTime + offsetRef.current
        if (now >= start - 0.05 && now < end) {
          clearStall()
          watchForStall()
        }
        // Wrap on the file's last frame too: waiting for `ended` adds the
        // end-of-file stop to the restart seek.
        if (now >= end || (!el.paused && atLastFrame(el, mediaTime, step))) {
          el.currentTime = loopRestartTime(el, start - offsetRef.current)
          watchForStall()
        }
      }
      frameRequest = el.requestVideoFrameCallback(onVideoFrame)
    }
    const onEnded = () => {
      if (!isCurrentPlayback()) return
      el.currentTime = loopRestartTime(el, start - offsetRef.current)
      if (expectsPlayback()) playVideo(el)
      watchForStall()
    }
    const onPause = () => {
      if (expectsPlayback()) watchForStall()
      else clearStall()
    }
    const onVisibilityChange = () => {
      if (document.hidden) clearStall()
      else watchForStall()
    }
    el.addEventListener('timeupdate', onTimeUpdate)
    el.addEventListener('ended', onEnded)
    el.addEventListener('play', watchForStall)
    el.addEventListener('pause', onPause)
    el.addEventListener('seeking', watchForStall)
    const onWaiting = () => {
      if (!isCurrentPlayback()) return
      setBuffering(true)
      watchForStall()
    }
    el.addEventListener('waiting', onWaiting)
    el.addEventListener('stalled', onWaiting)
    document.addEventListener('visibilitychange', onVisibilityChange)
    if (usesFrameCallbacks) frameRequest = el.requestVideoFrameCallback(onVideoFrame)
    watchForStall()
    return () => {
      clearStall()
      if (frameRequest != null) el.cancelVideoFrameCallback(frameRequest)
      el.removeEventListener('timeupdate', onTimeUpdate)
      el.removeEventListener('ended', onEnded)
      el.removeEventListener('play', watchForStall)
      el.removeEventListener('pause', onPause)
      el.removeEventListener('seeking', watchForStall)
      el.removeEventListener('waiting', onWaiting)
      el.removeEventListener('stalled', onWaiting)
      document.removeEventListener('visibilitychange', onVisibilityChange)
    }
  }, [loopStart, loopEnd, speedIdx, activeCandidateId, isMobile, playbackIdentity, initializeVideo, recoverVideo, playVideo, unplayable])

  const triggerFlash = useCallback((tone: 'kept' | 'rejected' | 'skipped', label: string) => {
    if (flashTimer.current) window.clearTimeout(flashTimer.current)
    setFlash({ tone, label })
    flashTimer.current = window.setTimeout(() => setFlash(null), 550)
  }, [])

  const scheduleAutosave = useCallback((candidateId: number, patch: CandidatePatch) => {
    const existing = pendingPatchesRef.current.get(candidateId) ?? {}
    pendingPatchesRef.current.set(candidateId, { ...existing, ...patch })
    clearCandidateTimer(candidateId)
    setSaveState('saving')
    const tid = window.setTimeout(() => {
      autosaveTimersRef.current.delete(candidateId)
      flushAutosave(candidateId)
    }, 420)
    autosaveTimersRef.current.set(candidateId, tid)
  }, [clearCandidateTimer, flushAutosave])

  const updateDraft = useCallback((partial: Partial<Draft>, immediatePatch?: CandidatePatch) => {
    const currentActive = active
    if (!currentActive || inFlightRemovedRef.current.has(currentActive.id)) return
    setDraft((prev) => prev?.candidateId === currentActive.id ? { ...prev, value: { ...prev.value, ...partial } } : prev)
    if (immediatePatch && !editingRecent) {
      scheduleAutosave(currentActive.id, immediatePatch)
    }
  }, [active, editingRecent, scheduleAutosave])

  const nudgeBound = useCallback((edge: 'start' | 'end', delta: number) => {
    if (!active || !draft || editingPublished || inFlightRemovedRef.current.has(active.id)) return
    const maxDur = active.video_duration_seconds ?? draft.trimmed_end_s + 30
    let nextStart = draft.trimmed_start_s
    let nextEnd = draft.trimmed_end_s
    if (edge === 'start') {
      const minStart = Math.max(0, nextEnd - MAX_CLIP_SPAN_S)
      nextStart = Math.max(minStart, Math.min(nextEnd - 1, Math.round((nextStart + delta) * 10) / 10))
    } else {
      const maxEnd = Math.min(maxDur, nextStart + MAX_CLIP_SPAN_S)
      nextEnd = Math.min(maxEnd, Math.max(nextStart + 1, Math.round((nextEnd + delta) * 10) / 10))
    }
    if (nextStart === draft.trimmed_start_s && nextEnd === draft.trimmed_end_s) return
    if (!editingRecent) trimDirtyRef.current.add(active.id)
    setDraft({ candidateId: active.id, value: { ...draft, trimmed_start_s: nextStart, trimmed_end_s: nextEnd } })
    if (videoRef.current && videoRef.current.readyState >= 1) {
      const target = edge === 'start' ? nextStart : Math.max(nextStart, nextEnd - 1.2)
      videoRef.current.currentTime = Math.max(0, target - offsetRef.current)
    }
    if (!editingRecent && !(selfTriageRef.current && tab === 'pending')) {
      scheduleAutosave(active.id, { trimmed_start_s: nextStart, trimmed_end_s: nextEnd })
    }
  }, [active, draft, tab, editingRecent, editingPublished, scheduleAutosave])

  const forgetRotation = useCallback((candidateId: number) => {
    setRotation((previous) => {
      if (!previous.has(candidateId)) return previous
      const next = new Map(previous)
      next.delete(candidateId)
      return next
    })
  }, [])

  const setUndo = useCallback((entry: UndoEntry) => {
    if (undoTimer.current) window.clearTimeout(undoTimer.current)
    setUndoEntry(entry)
    undoTimer.current = window.setTimeout(() => setUndoEntry(null), 6500)
  }, [])

  // Sorting shows at once, even with no connection; an assignment is sent only when
  // the answers the server confirmed support it, and comes back to the queue otherwise.
  const flushSorted = useCallback(() => {
    const held = heldSorts.current
    if (!held.size) return
    const view = new Map(likenessLocal.current)
    for (const id of held.keys()) view.set(id, 'open')
    const sure = new Map<number, number>()
    for (const data of new Set([...held.values()].map((entry) => entry.data))) {
      for (const item of sortable(data, view)) sure.set(item.id, item.diver_id)
    }
    const unsaved = [...likenessLocal.current.values()].some((now) => typeof now === 'object' && now.saved === false)
    for (const [id, { item, op, key, candidate, state, sessionId, after, gen }] of [...held]) {
      const live = () => mountedRef.current && gen === generation.current
      const back = (clip?: ClipCandidate) => {
        if (!live()) return
        likenessLocal.current.set(id, 'manual')
        forgetRotation(id)
        // Undo already brought it back.
        if (state.restored || !clip || clip.skipped_at) return
        setTriagedByTab((prev) => ({ ...prev, pending: Math.max(0, prev.pending - 1) }))
        setItems((prev) => (prev.some((it) => it.id === clip.id) ? prev : [...prev, clip]))
      }
      // A change of tab or filter in between only stops the updates to the list on screen.
      if (state.cancelled) {
        held.delete(id)
      } else if (sure.get(id) === item.diver_id) {
        held.delete(id)
        triageTelemetry.track('auto_assigned', { candidate_id: id, session_id: sessionId, data: { diver_id: item.diver_id, after } })
        state.ops.set(id, op)
        state.writes.set(id, queuePatch(id, {
          triage_status: 'kept', diver_id: item.diver_id, sync_partner_id: null, confirm_publish: false, auto_assigned: true, auto_op: op, auto_key: key,
        }, 'assign').then((saved) => {
          if (saved.triage_status === 'pending') {
            // Declined: the clip stays unnamed and returns to the queue.
            back(saved)
            return false
          }
          if (!saved.auto_declined) return true
          // Answered first by the server or another reviewer: not this page's to take back.
          if (state.restored && live()) {
            setItems((prev) => prev.filter((it) => it.id !== id))
            setTriagedByTab((prev) => ({ ...prev, pending: prev.pending + 1 }))
          }
          return false
        }).catch(() => {
          // Refused for good: back in the queue, unnamed.
          back(candidate)
          return false
        }))
      } else if (!unsaved) {
        // An answer it rested on was refused or undone.
        held.delete(id)
        back(candidate)
      }
    }
  }, [queuePatch, forgetRotation])

  // With no connection, go on with a clip whose preview is already on the phone.
  const playableNext = useCallback((rest: ClipCandidate[], wanted: number | null) => {
    if (typeof navigator === 'undefined' || navigator.onLine !== false) return wanted
    const playable = (item?: ClipCandidate) => mediaStoreRef.current?.get(item?.preview_url)?.status === 'ready'
    return playable(rest.find((item) => item.id === wanted)) ? wanted : rest.find(playable)?.id ?? wanted
  }, [])

  const roster = useMemo(() => Array.from(new Map(
    [...recents.divers, ...divers].map((diver) => [diver.id, diver]),
  ).values()), [recents.divers, divers])
  const rosterIds = useMemo(() => new Set(roster.map((diver) => diver.id)), [roster])
  const grouped = tab === 'pending' && draft?.assignment_mode === 'solo' && Boolean(active?.rotation_key)
  const sessionMatches = useMemo(() => grouped && active?.rotation_key
    ? solveSession(items, [...rotation.values()], active.rotation_key, rosterIds)
    : null, [grouped, active?.rotation_key, items, rotation, rosterIds])
  const likenessKey = !selfTriage && tab === 'pending' ? active?.rotation_key ?? null : null
  useEffect(() => {
    if (!likenessKey) return
    const controller = new AbortController()
    // Another session: its own likeness. What was answered and sorted in the last one stays, by clip.
    if (likenessLoaded.current.key !== likenessKey) setLikeness(null)
    const asked = Date.now()
    likenessLoaded.current = { key: likenessKey, at: asked }
    // Optional: without it every clip simply stays with the reviewer.
    Promise.resolve().then(() => getSessionLikeness(likenessKey, controller.signal)).then((payload) => {
      const data = decodeLikeness(payload)
      if (controller.signal.aborted) return
      setLikeness(data ? { key: likenessKey, data } : null)
      // What the server now knows replaces this page's memory of saved answers: another
      // reviewer may have renamed, rejected or skipped a clip. Answers on their way stay.
      for (const clip of data?.clips ?? []) {
        const now = likenessLocal.current.get(clip.id)
        // An answer saved after this was asked is newer than what the server said.
        // Undone here, yet the server still holds a name or a skip for it: it stays with the reviewer.
        if (now === 'open' && clip.state !== 'pending') likenessLocal.current.set(clip.id, 'manual')
        if (typeof now !== 'object' || now.saved === false || (now.at ?? 0) >= asked || heldSorts.current.has(clip.id)) continue
        if (!now.auto || clip.state !== 'pending') likenessLocal.current.delete(clip.id)
      }
      // Clips named meanwhile, by the server or someone else, leave the queue; the one on screen stays.
      const named = new Set((data?.clips ?? []).flatMap((clip) => (
        clip.state === 'named' && !likenessLocal.current.has(clip.id) && clip.id !== activeIdRef.current ? [clip.id] : []
      )))
      const gone = itemsRef.current.filter((item) => named.has(item.id) && item.rotation_key === likenessKey).length
      if (!gone || tabRef.current !== 'pending') return
      setItems((prev) => prev.filter((item) => !named.has(item.id)))
      setTriagedByTab((prev) => ({ ...prev, pending: prev.pending + gone }))
    }).catch(() => undefined)
    return () => controller.abort()
  }, [likenessKey, likenessTick])
  useEffect(() => {
    // Back online or back in front: the server may have sorted clips meanwhile.
    const refresh = () => {
      if (document.visibilityState === 'visible' && Date.now() - likenessLoaded.current.at > 60_000) setLikenessTick((tick) => tick + 1)
    }
    window.addEventListener('online', refresh)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      window.removeEventListener('online', refresh)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [])
  const quickOrder = useRef<{ grouped?: boolean; clipId: number | null; ids: number[]; likely: number | null; ranking: number[] }>(
    { clipId: null, ids: [], likely: null, ranking: [] },
  )
  if (quickOrder.current.grouped !== grouped || quickOrder.current.clipId !== activeCandidateId || !quickOrder.current.ids.length) {
    // Likely divers for this turn first, then recent ones; frozen per clip so chips never jump.
    const match = active && sessionMatches?.get(active.id)
    const likely = tab !== 'pending' ? [] : match?.ranking ??
      rankRotation(rotation.values(), active?.rotation_key, active?.rotation_t, active?.id)
        .filter((id) => rosterIds.has(id))
    quickOrder.current = {
      clipId: activeCandidateId,
      grouped,
      ids: Array.from(new Set([...likely, ...roster.map((diver) => diver.id)])).slice(0, 6),
      likely: likely[0] ?? null,
      ranking: likely,
    }
  }
  const quickDivers = quickOrder.current.ids
    .map((id) => roster.find((diver) => diver.id === id))
    .filter((diver): diver is TriageDiver => diver !== undefined)
  const selectedDiverObj = roster.find((diver) => diver.id === draft?.diver_id)
  const logDecision = useCallback((action: string, data: Record<string, unknown> = {}) => {
    const stats = clipStatsRef.current
    const diverId = data.diver_id as number | undefined
    logTriage('decision', {
      action,
      express: telemetryRef.current.expressMode,
      plays: stats.plays,
      peeks: stats.peeks,
      letters: stats.letters,
      ...(diverId != null ? {
        suggested_rank: quickOrder.current.ranking.indexOf(diverId),
        chip_rank: quickOrder.current.ids.indexOf(diverId),
      } : {}),
      ...data,
    })
  }, [logTriage])

  /** Enter assigns the diver whose turn it probably is, until another diver is picked. */
  const likelyDiver = tab === 'pending' && draft && draft.diver_id == null
    ? roster.find((diver) => diver.id === quickOrder.current.likely) ?? null
    : null

  useEffect(() => {
    if (activeCandidateId == null) return
    clipStatsRef.current = { id: activeCandidateId, shownAt: performance.now(), plays: 0, peeks: 0, letters: 0, ready: false }
    const clip = telemetryRef.current.active
    logTriage('clip_shown', {
      suggested: quickOrder.current.ranking.slice(0, 3),
      queue: itemsRef.current.length,
      preview: Boolean(clip?.preview_url),
      local: mediaStoreRef.current?.get(clip?.preview_url)?.status === 'ready',
      detection: clip?.detection_s != null,
    })
  }, [activeCandidateId, tab, logTriage])

  useEffect(() => {
    const onPointer = (event: PointerEvent) => {
      lastInputRef.current = event.pointerType === 'touch' ? 'touch' : 'pointer'
    }
    window.addEventListener('pointerdown', onPointer, true)
    return () => window.removeEventListener('pointerdown', onPointer, true)
  }, [])
  const codeClean = (draft?.dive_code ?? '').trim().toUpperCase()
  const codeValid = CODE_RE.test(codeClean)
  const isSynchro = Boolean(draft?.assignment_mode === 'synchro' && draft.other_diver_ids.length > 0)
  const ratingSlot = ratingSlotOverride ?? (draft?.firstRating ? 2 : 1)
  const canAssign = draft?.diver_id != null && (draft.assignment_mode === 'solo' || draft.other_diver_ids.length > 0)
  // A synchro pair published before per-diver ratings keeps its single
  // letter for unrelated corrections; changing it needs both divers' letters.
  const legacySynchroRating = Boolean(isSynchro && active?.dive_id != null && !active.partner_performance
    && draft?.firstRating && draft.firstRating === active.performance && !draft.secondRating)
  const hasRequiredRating = isSynchro
    ? Boolean(draft?.firstRating && (draft?.secondRating || legacySynchroRating))
    : Boolean(draft?.firstRating)
  const isCompleteDraft = Boolean(draft?.diver_id && codeValid && draft.height && draft.platform_type && hasRequiredRating)
  const detailStep: DetailStep | null = !editingDetails || !draft ? null
    : !codeValid ? 'code'
      : !(draft.height && draft.platform_type) ? 'apparatus'
        : hasRequiredRating ? 'done' : 'rating'
  const detailStepRef = useRef(detailStep)
  detailStepRef.current = detailStep
  // Divers repeat a dive and stay on one board, so Enter offers this diver's last code and height.
  const sameDiverItems = draft?.diver_id == null ? [] : items.filter((item) => item.id !== active?.id && item.diver_id === draft.diver_id)
  const sameDiverApparatus = sameDiverItems.find((item) => item.height && item.platform_type)
  const suggestedApparatus: Apparatus | null = (draft?.diver_id != null ? apparatusMemory.byDiver[draft.diver_id] : undefined)
    ?? (sameDiverApparatus?.height && sameDiverApparatus.platform_type
      ? { platform_type: sameDiverApparatus.platform_type, height: sameDiverApparatus.height }
      : apparatusMemory.last)
  const suggestedCode = detailStep === 'code' && !codeClean && draft?.diver_id != null
    ? recents.codes.find((item) => item.diverIds.includes(draft.diver_id!))?.code
      ?? sameDiverItems.map((item) => item.dive_code?.toUpperCase() ?? '').find((code) => CODE_RE.test(code))
      ?? null
    : null
  const typedMatches = useMemo(() => {
    if (!typed) return []
    const remote = remoteMatches?.query === typed ? remoteMatches.items : []
    const ranked = rankDivers(typed, Array.from(new Map([...roster, ...remote].map((diver) => [diver.id, diver])).values()))
    // Server search also matches aliases, so keep its confirmed hits after the locally ranked ones.
    const localIds = new Set(ranked.map((diver) => diver.id))
    return [...ranked, ...remote.filter((diver) => !localIds.has(diver.id))].slice(0, 6)
  }, [typed, roster, remoteMatches])

  // Divers outside the session roster still surface while typing.
  useEffect(() => {
    if (typed.length < 2) return
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      void listClipTriageDivers({ q: typed, session_id: sessionFilter, limit: 12 }, controller.signal)
        .then(({ items: found }) => {
          if (!controller.signal.aborted) setRemoteMatches({ query: typed, items: found })
        })
        .catch(() => {})
    }, 150)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [typed, sessionFilter])

  const rememberDiver = useCallback((diver: TriageDiver) => {
    setRecents((previous) => ({
      ...previous,
      divers: [diver, ...previous.divers.filter((recent) => recent.id !== diver.id)].slice(0, 12),
    }))
  }, [])

  const refreshSummary = useCallback(() => {
    void getClipTriageSummary(undefined, sessionFilter).then((s) => {
      if (mountedRef.current) applySummary(s)
    }).catch(() => {})
  }, [applySummary, sessionFilter])

  const closeRecentEdit = useCallback(() => {
    setSearch((previous) => {
      const next = new URLSearchParams(previous)
      next.delete('clip')
      return next
    }, { replace: true })
  }, [setSearch])

  const commitKeep = useCallback(async (overrideDiver?: TriageDiver) => {
    if (!active || !draft || !ownDraft || inFlightRemovedRef.current.has(active.id)) return
    const diverId = overrideDiver?.id ?? draft.diver_id
    if (diverId == null || (!overrideDiver && !canAssign)) return
    if (editingDetails && codeClean && !codeValid) {
      codeInputRef.current?.focus()
      return
    }
    const publishedDiveId = editingRecent ? active.dive_id : null
    if (publishedDiveId != null && !isCompleteDraft) return

    clearCandidateTimer(active.id)
    const buffered = pendingPatchesRef.current.get(active.id) ?? {}
    pendingPatchesRef.current.delete(active.id)

    const diverName = overrideDiver?.display_name ?? selectedDiverObj?.display_name ?? active.diver_name ?? ''
    logDecision(tab === 'pending' ? 'assign' : editingRecent ? 'save_recent' : isCompleteDraft ? 'publish' : 'save_draft', {
      diver_id: diverId,
      mode: draft.assignment_mode,
      extra_divers: draft.other_diver_ids.length,
      ...(tab === 'pending' ? {} : {
        code: codeClean || null,
        apparatus: draft.platform_type && draft.height ? `${draft.platform_type}:${draft.height}` : null,
        phased: Boolean(draft.secondRating),
      }),
    })
    const complete = editingDetails && isCompleteDraft
    const groupAssignment = tab === 'pending' && draft.assignment_mode === 'multiple'
    const patch: CandidatePatch = publishedDiveId == null
      ? { ...buffered, triage_status: 'kept' }
      : { published_dive_id: publishedDiveId }
    if (tab === 'pending') {
      patch.diver_id = diverId
      patch.sync_partner_id = draft.assignment_mode === 'synchro' ? draft.other_diver_ids[0] : null
      if (groupAssignment) patch.additional_diver_ids = draft.other_diver_ids
      patch.confirm_publish = false
    } else {
      Object.assign(patch, detailChanges(draft, codeClean, publishedDiveId == null ? undefined : active))
      if (publishedDiveId == null) {
        if (diverId !== active.diver_id) patch.diver_id = diverId
        const partnerId = draft.other_diver_ids[0] ?? null
        if (partnerId !== (active.sync_partner_id ?? null)) patch.sync_partner_id = partnerId
        patch.visibility = draft.visibility
        patch.confirm_publish = complete && (!editingRecent || active.publish_requested)
      }
    }
    const recentTrimChanged = editingRecent && (
      draft.trimmed_start_s !== active.effective_start_s || draft.trimmed_end_s !== active.effective_end_s
    )
    if (publishedDiveId == null && (trimDirtyRef.current.has(active.id) || recentTrimChanged)) {
      patch.trimmed_start_s = draft.trimmed_start_s
      patch.trimmed_end_s = draft.trimmed_end_s
      trimDirtyRef.current.delete(active.id)
    }
    if (publishedDiveId != null && Object.keys(patch).length === 1) {
      closeRecentEdit()
      return
    }

    const snapshot = active
    const opGen = generation.current
    const pending = tab === 'pending'
    // Queue decisions never wait for the network; only a published dive's edit does.
    const optimistic = !editingRecent
    const position = itemsRef.current.findIndex((item) => item.id === snapshot.id)
    let nextActiveId: number | null = itemsRef.current[position + 1]?.id ?? null
    const rotationEntry: RotationEntry | null = pending && snapshot.rotation_key && snapshot.rotation_t != null
      ? { id: snapshot.id, key: snapshot.rotation_key, t: snapshot.rotation_t, diver_ids: [diverId, ...draft.other_diver_ids] }
      : null
    if (pending) {
      likenessLocal.current.set(snapshot.id, draft.assignment_mode === 'solo' ? { diver: diverId, auto: false, saved: false } : 'closed')
    }
    // Clips that clearly show an already named diver sort themselves after this answer.
    const sorted: Sorted[] = grouped && rotationEntry && draft.assignment_mode === 'solo' && likeness?.key === rotationEntry.key
      ? sortable(likeness.data, likenessLocal.current, true) : []
    const sortedIds = new Set(sorted.map((item) => item.id))
    const sortedState = { cancelled: false, restored: false, writes: new Map<number, Promise<boolean>>(), ops: new Map<number, string>() }
    const sortedEntries: RotationEntry[] = rotationEntry
      ? sorted.map((item) => ({ id: item.id, key: rotationEntry.key, t: item.t, diver_ids: [item.diver_id] })) : []
    const sortedCandidates = sorted.map((item) => ({
      id: item.id, candidate: itemsRef.current.find((candidate) => candidate.id === item.id),
    }))
    for (const [index, item] of sorted.entries()) {
      likenessLocal.current.set(item.id, { diver: item.diver_id, auto: true })
      heldSorts.current.set(item.id, {
        item, data: likeness!.data, key: likeness!.key, op: crypto.randomUUID(), candidate: sortedCandidates[index].candidate, state: sortedState, sessionId: snapshot.session_id, after: snapshot.id, gen: opGen,
      })
    }
    const dropSorted = () => {
      for (const item of sorted) {
        likenessLocal.current.set(item.id, 'manual')
        heldSorts.current.delete(item.id)
        // One already sent on the strength of saved answers is taken back, as Undo does.
        void sortedState.writes.get(item.id)?.then((landed) => (landed ? queuePatch(item.id, {
          triage_status: 'pending', auto_assigned: false, auto_op: sortedState.ops.get(item.id),
        }, 'undo') : undefined)).catch(() => undefined)
      }
      if (!sorted.length) return
      setRotation((previous) => {
        const next = new Map(previous)
        for (const item of sorted) next.delete(item.id)
        return next
      })
    }
    if (sorted.length) {
      const next = itemsRef.current.find((item, index) => index > position && !sortedIds.has(item.id))
      nextActiveId = next?.id ?? null
    }
    if (grouped && rotationEntry && draft.assignment_mode === 'solo') {
      // Recompute after the human decision, even if it contradicted our guess.
      // Keep the underlying page order intact for pagination, rollback and undo.
      const remaining = itemsRef.current.filter(item => item.id !== snapshot.id && !sortedIds.has(item.id))
      const confirmed = new Map(rotation).set(snapshot.id, rotationEntry)
      for (const entry of sortedEntries) confirmed.set(entry.id, entry)
      // A diver just picked from remote search might not yet be a recent.
      const eligible = rosterIds.has(diverId) ? rosterIds : new Set(rosterIds).add(diverId)
      const matches = solveSession(remaining, [...confirmed.values()], rotationEntry.key, eligible)
      nextActiveId = nextReview(matches, diverId) ?? remaining[0]?.id ?? null
    }
    if (pending) {
      nextActiveId = playableNext(itemsRef.current.filter((item) => item.id !== snapshot.id && !sortedIds.has(item.id)), nextActiveId)
    }
    const advanceAssignment = () => {
      if (rotationEntry) {
        setRotation((previous) => {
          const next = new Map(previous).set(rotationEntry.id, rotationEntry)
          for (const entry of sortedEntries) next.set(entry.id, entry)
          return next
        })
      }
      hapticPulse(14)
      triggerFlash('kept', sorted.length
        ? t('clipTriage.flashKeptSorted', { diver: diverName, count: sorted.length })
        : t('clipTriage.flashKept', { diver: diverName }))
      setTriagedByTab((prev) => ({ ...prev, pending: prev.pending + 1 + sorted.length }))
      setItems((prev) => prev.filter((it) => it.id !== snapshot.id && !sortedIds.has(it.id)))
      setActiveId(nextActiveId)
    }
    const advanceDetails = () => {
      // Incomplete drafts remain in storage and can be reopened after this pass.
      hapticPulse(14)
      setTriagedByTab((prev) => ({ ...prev, incomplete: prev.incomplete + 1 }))
      if (!complete) setDeferredDraftsInPass((n) => n + 1)
      setItems((prev) => prev.filter((it) => it.id !== snapshot.id))
      if (activeIdRef.current === snapshot.id) setActiveId(nextActiveId)
    }
    const rememberDetails = () => {
      if (!pending && draft.height && draft.platform_type) {
        const remembered: Apparatus = { platform_type: draft.platform_type, height: draft.height }
        setApparatusMemory((previous) => ({
          last: remembered,
          byDiver: { ...previous.byDiver, [diverId]: remembered },
        }))
      }
      if (!pending && codeValid) {
        const diverIds = [diverId, ...draft.other_diver_ids]
        setRecents((previous) => ({
          ...previous,
          codes: [
            { code: codeClean, diverIds },
            ...previous.codes.filter((item) => item.code !== codeClean || !item.diverIds.some((id) => diverIds.includes(id))),
          ].slice(0, 60),
        }))
      }
    }
    // Details come back as the reviewer left them; an undone assignment reopens the choice.
    const { triage_status: _status, confirm_publish: _confirm, additional_diver_ids: _extra, ...typed } = patch
    const asTyped = {
      ...snapshot,
      ...typed,
      ...(diverId !== snapshot.diver_id ? { diver_name: diverName } : {}),
    } as ClipCandidate
    const undo = !editingRecent && !groupAssignment && !(complete && snapshot.extraction_status === 'ready')
      ? {
        candidate: pending ? snapshot : asTyped,
        label: complete
          ? t(selfTriage ? 'clipTriage.selfTriage.undoKeptComplete' : 'clipTriage.undoKeptComplete', { code: codeClean, diver: diverName })
          : sorted.length
            ? t('clipTriage.undoKeptSorted', { diver: diverName, count: sorted.length })
            : t(selfTriage ? 'clipTriage.selfTriage.undoKeptDraft' : 'clipTriage.undoKeptDraft', { diver: diverName }),
        previousTab: tab,
        originGen: opGen,
        wasIncompleteDraft: !pending && !complete,
        sorted: sortedCandidates,
        sortedState,
      }
      : null
    setQueueActionPending(snapshot.id, true)
    if (optimistic) {
      if (pending) advanceAssignment()
      else advanceDetails()
      rememberDetails()
    } else {
      setSaveState('saving')
    }
    if (undo) setUndo(undo)
    else clearUndo()

    try {
      if (optimistic) {
        await queuePatch(snapshot.id, patch, pending ? 'assign' : complete ? 'publish' : 'save_draft')
        // Only once the reviewer's own answer is saved: it is what they rest on.
        if (pending && draft.assignment_mode === 'solo' && typeof likenessLocal.current.get(snapshot.id) === 'object') {
          likenessLocal.current.set(snapshot.id, { diver: diverId, auto: false, saved: true, at: Date.now() })
          // Vectors keep arriving while a session is reviewed: read them again now and then.
          if (Date.now() - likenessLoaded.current.at > 60_000) setLikenessTick((tick) => tick + 1)
        }
      } else {
        await enqueueCandidateOp(snapshot.id, async () => {
          try {
            return await patchClipCandidate(snapshot.id, patch)
          } catch (err) {
            const status = (err as { response?: { status?: number } })?.response?.status
            if (status !== 409 || publishedDiveId != null || !complete || recentTrimChanged
              || draft.visibility !== snapshot.visibility || !mountedRef.current || opGen !== generation.current) throw err
            // The worker can publish an already confirmed clip while the editor is open.
            const published = await getClipTriageCandidate(snapshot.id)
            if (published.dive_id == null || !published.can_edit_published_details
              || !mountedRef.current || opGen !== generation.current) throw err
            const changes = detailChanges(draft, codeClean, snapshot)
            return Object.keys(changes).length > 0
              ? patchClipCandidate(snapshot.id, { ...changes, published_dive_id: published.dive_id })
              : published
          }
        })
      }
      if (!mountedRef.current) return
      refreshSummary()
      if (!optimistic) rememberDetails()
      if (opGen !== generation.current) return
      if (editingRecent) closeRecentEdit()
    } catch (error) {
      // A remembered diver whose profile no longer exists: stop offering it.
      const refused = (error as {
        response?: { status?: number; data?: { detail?: unknown }; headers?: Record<string, unknown> }
      })?.response
      const diverGone = refused?.status === 404 && refused.data?.detail === 'Diver not found'
      if (diverGone) {
        // The server names the missing ones; the list on the page is only its first page.
        const missing = new Set(String(refused?.headers?.['x-missing-divers'] ?? '').split(',').map(Number))
        setRecents((previous) => ({ ...previous, divers: previous.divers.filter((diver) => !missing.has(diver.id)) }))
      }
      if (optimistic && pending) {
        // Whatever is on screen by now: the refused answer is no reference, and what rested on it comes back.
        likenessLocal.current.set(snapshot.id, 'open')
        dropSorted()
      }
      if (!mountedRef.current || opGen !== generation.current) return
      if (!editingRecent && patch.trimmed_start_s != null) trimDirtyRef.current.add(snapshot.id)
      if (optimistic) {
        // The server refused it: bring the clip back to the front, edits kept and still unsent.
        if (publishedDiveId == null) {
          const { trimmed_start_s: _start, trimmed_end_s: _end, published_dive_id: _dive, ...unsent } = typed
          pendingPatchesRef.current.set(snapshot.id, { ...unsent, ...pendingPatchesRef.current.get(snapshot.id) })
        }
        setItems((prev) => [asTyped, ...prev.filter((it) => it.id !== snapshot.id)])
        setActiveId(snapshot.id)
        if (pending) {
          setTriagedByTab((prev) => ({ ...prev, pending: Math.max(0, prev.pending - 1) }))
          forgetRotation(snapshot.id)
          if (sorted.length) {
            // They come back unnamed.
            const back = sortedCandidates.flatMap((item) => (item.candidate ? [item.candidate] : []))
            setItems((prev) => [...prev, ...back.filter((item) => !prev.some((it) => it.id === item.id))])
            setTriagedByTab((prev) => ({ ...prev, pending: Math.max(0, prev.pending - sorted.length) }))
          }
        } else {
          setTriagedByTab((prev) => ({ ...prev, incomplete: Math.max(0, prev.incomplete - 1) }))
          if (!complete) setDeferredDraftsInPass((n) => Math.max(0, n - 1))
        }
      }
      setUndoEntry((prev) => (prev?.candidate.id === snapshot.id ? null : prev))
      setSaveState('error')
      setError(t(diverGone ? 'clipTriage.diverGone' : 'clipTriage.saveError'))
    } finally {
      setQueueActionPending(snapshot.id, false)
      // Saved or refused, what was sorted on screen can now be sent or must come back.
      flushSorted()
    }
  }, [flushSorted, active, draft, ownDraft, tab, grouped, likeness, rotation, rosterIds, editingDetails, editingRecent, closeRecentEdit, canAssign, isCompleteDraft, selectedDiverObj, codeValid, codeClean, t,
    clearCandidateTimer, enqueueCandidateOp, queuePatch, refreshSummary, triggerFlash, setUndo, clearUndo, setQueueActionPending, forgetRotation, logDecision])

  // A new clip starts on its first missing step.
  useEffect(() => { setJourneyCardOverride(null) }, [activeId])

  const handleDiverChipClick = useCallback((diver: TriageDiver) => {
    if (tab !== 'pending' || !draft || inFlightRemovedRef.current.has(activeIdRef.current ?? -1)) return
    setShowDiverSearch(false)
    const selected = [draft.diver_id, ...draft.other_diver_ids].filter((id): id is number => id != null)
    const alreadySelected = selected.includes(diver.id)
    if (!alreadySelected) rememberDiver(diver)
    if (expressMode && draft.assignment_mode === 'solo') {
      void commitKeep(diver)
      return
    }
    if (draft.assignment_mode === 'solo') {
      updateDraft({ diver_id: alreadySelected ? null : diver.id })
      return
    }
    const limit = draft.assignment_mode === 'synchro' ? 2 : MAX_ASSIGNED_DIVERS
    const next = alreadySelected
      ? selected.filter((id) => id !== diver.id)
      : [...selected, diver.id].slice(0, limit)
    updateDraft({ diver_id: next[0] ?? null, other_diver_ids: next.slice(1) })
  }, [tab, draft, expressMode, commitKeep, rememberDiver, updateDraft])

  /** Keyboard pick: assigns like a tap, but never unassigns the solo diver already chosen. */
  const pickTyped = useCallback((diver: TriageDiver) => {
    setTyped('')
    setTypedFocus(0)
    if (draft?.assignment_mode === 'solo' && draft.diver_id === diver.id && !expressMode) return
    handleDiverChipClick(diver)
  }, [draft, expressMode, handleDiverChipClick])

  const applyApparatus = useCallback((value: { platform_type: ClipApparatus; height: string } | null) => {
    const diverId = draftRef.current?.diver_id
    logTriage('detail_field', { field: 'apparatus', value: value ? `${value.platform_type}:${value.height}` : null })
    if (value) {
      const remembered = { platform_type: value.platform_type, height: value.height }
      setApparatusMemory((previous) => ({
        last: remembered,
        byDiver: diverId == null ? previous.byDiver : { ...previous.byDiver, [diverId]: remembered },
      }))
    }
    updateDraft(
      value ? { height: value.height, platform_type: value.platform_type } : { height: '', platform_type: null },
      value ? { height: value.height, platform_type: value.platform_type } : { height: null, platform_type: null },
    )
  }, [updateDraft, logTriage])

  const applyRating = useCallback((slot: RatingSlot, letter: string | null) => {
    const current = draftRef.current
    if (!current || (slot === 2 && !current.firstRating)) return
    const first = slot === 1 ? letter : current.firstRating
    const second = first ? (slot === 2 ? letter : current.secondRating) : null
    const synchro = isSynchroDraft(current)
    logTriage('detail_field', { field: synchro ? `diver${slot}` : slot === 1 && !second ? 'rating' : `phase${slot}`, value: letter })
    updateDraft(
      { firstRating: first, secondRating: second },
      ratingChanges(first, second, synchro, { first: current.firstRating, second: current.secondRating }),
    )
    setRatingSlotOverride(null)
  }, [updateDraft, logTriage])

  /** Backspace removes the last rating, or reopens the preceding detail. */
  const stepBack = useCallback(() => {
    const current = draftRef.current
    const step = detailStepRef.current
    if (!current || !step || step === 'code') return
    if (step === 'apparatus') codeInputRef.current?.focus()
    // Synchro waits on the partner's letter in this step: clear diver 1 first.
    else if (step === 'rating') {
      if (current.firstRating) applyRating(1, null)
      else applyApparatus(null)
    } else applyRating(current.secondRating ? 2 : 1, null)
  }, [applyApparatus, applyRating])

  const commitReject = useCallback(async () => {
    if (selfTriage || !active || editingRecent || inFlightRemovedRef.current.has(active.id)) return
    logDecision('reject')
    likenessLocal.current.set(active.id, 'closed')
    clearCandidateTimer(active.id)
    pendingPatchesRef.current.delete(active.id)
    trimDirtyRef.current.delete(active.id)

    const snapshot = active
    const opGen = generation.current
    const remaining = itemsRef.current.filter((it) => it.id !== snapshot.id)
    const nextActiveId = playableNext(remaining, remaining[0]?.id ?? null)

    const rejectTab: 'pending' | 'incomplete' = tab === 'incomplete' ? 'incomplete' : 'pending'
    setQueueActionPending(snapshot.id, true)
    hapticPulse(10)
    triggerFlash('rejected', t('clipTriage.flashRejected'))
    setTriagedByTab((prev) => ({ ...prev, [rejectTab]: prev[rejectTab] + 1 }))
    setItems(remaining)
    setActiveId(nextActiveId)
    setUndo({
      candidate: snapshot,
      label: t('clipTriage.undoRejected'),
      previousTab: tab,
      originGen: opGen,
    })

    try {
      await queuePatch(snapshot.id, { triage_status: 'rejected', reject_reason: 'false_positive' }, 'reject')
      refreshSummary()
    } catch {
      if (!mountedRef.current || opGen !== generation.current) return
      setItems((prev) => [snapshot, ...prev.filter((it) => it.id !== snapshot.id)])
      setActiveId(snapshot.id)
      setTriagedByTab((prev) => ({ ...prev, [rejectTab]: Math.max(0, prev[rejectTab] - 1) }))
      setUndoEntry((prev) => (prev?.candidate.id === snapshot.id ? null : prev))
      setError(t('clipTriage.saveError'))
    } finally {
      setQueueActionPending(snapshot.id, false)
    }
  }, [selfTriage, active, editingRecent, clearCandidateTimer, t, tab, triggerFlash, setUndo, refreshSummary, queuePatch, setQueueActionPending, logDecision])

  const commitReturnToSkipped = useCallback(async () => {
    if (!selfTriage || tab !== 'incomplete' || !active || editingRecent || inFlightRemovedRef.current.has(active.id)) return
    clearCandidateTimer(active.id)
    pendingPatchesRef.current.delete(active.id)
    trimDirtyRef.current.delete(active.id)
    const snapshot = active
    const opGen = generation.current
    const remaining = itemsRef.current.filter((it) => it.id !== snapshot.id)
    setQueueActionPending(snapshot.id, true)
    hapticPulse(10)
    triggerFlash('skipped', t('clipTriage.selfTriage.flashReturned'))
    setTriagedByTab((prev) => ({ ...prev, incomplete: prev.incomplete + 1 }))
    setItems(remaining)
    setActiveId(playableNext(remaining, remaining[0]?.id ?? null))
    clearUndo()
    try {
      await queuePatch(snapshot.id, { triage_status: 'pending' }, 'undo')
      refreshSummary()
    } catch {
      if (!mountedRef.current || opGen !== generation.current) return
      setItems((prev) => [snapshot, ...prev.filter((it) => it.id !== snapshot.id)])
      setActiveId(snapshot.id)
      setTriagedByTab((prev) => ({ ...prev, incomplete: Math.max(0, prev.incomplete - 1) }))
      setError(t('clipTriage.saveError'))
    } finally {
      setQueueActionPending(snapshot.id, false)
    }
  }, [selfTriage, tab, active, editingRecent, clearCandidateTimer, t, triggerFlash, clearUndo, queuePatch, refreshSummary, setQueueActionPending])

  const commitSkip = useCallback(async () => {
    if (tab !== 'pending' || !active || inFlightRemovedRef.current.has(active.id)) return
    const snapshot = active
    const opGen = generation.current
    if (selfTriage) {
      // Self-triage skip is strictly local so the clip stays available for other divers.
      passedIdsRef.current.add(snapshot.id)
      setPassedCount(passedIdsRef.current.size)
      triggerFlash('skipped', t('clipTriage.selfTriage.flashPassed'))
      const remaining = itemsRef.current.filter((item) => item.id !== snapshot.id)
      setItems(remaining)
      setActiveId(playableNext(remaining, remaining[0]?.id ?? null))
      setTriagedByTab((prev) => ({ ...prev, pending: prev.pending + 1 }))
      setUndo({
        candidate: snapshot,
        label: t('clipTriage.selfTriage.flashPassed'),
        previousTab: tab,
        originGen: opGen,
        undoPassed: true,
      })
      return
    }
    logDecision('skip', { likely: quickOrder.current.likely })
    likenessLocal.current.set(active.id, 'closed')
    flushAutosave(snapshot.id)
    setQueueActionPending(snapshot.id, true)
    triggerFlash('skipped', t('clipTriage.flashSkipped'))
    const remaining = itemsRef.current.filter((item) => item.id !== snapshot.id)
    setItems(remaining)
    setActiveId(playableNext(remaining, remaining[0]?.id ?? null))
    setTriagedByTab((prev) => ({ ...prev, pending: prev.pending + 1 }))
    setUndo({ candidate: snapshot, label: t('clipTriage.flashSkipped'), previousTab: tab, originGen: opGen })
    try {
      await queuePatch(snapshot.id, { skip: true }, 'skip')
      refreshSummary()
    } catch {
      if (!mountedRef.current || opGen !== generation.current) return
      setItems((items) => [snapshot, ...items.filter((item) => item.id !== snapshot.id)])
      setActiveId(snapshot.id)
      setTriagedByTab((prev) => ({ ...prev, pending: Math.max(0, prev.pending - 1) }))
      setUndoEntry((entry) => (entry?.candidate.id === snapshot.id ? null : entry))
      setError(t('clipTriage.saveError'))
    } finally {
      setQueueActionPending(snapshot.id, false)
    }
  }, [selfTriage, active, tab, flushAutosave, t, triggerFlash, queuePatch, refreshSummary, setUndo, setQueueActionPending, logDecision])

  const handleUndo = useCallback(async () => {
    if (!undoEntry) return
    const entry = undoEntry
    if (!selfTriageRef.current) {
      triageTelemetry.track('undo', {
        candidate_id: entry.candidate.id,
        session_id: entry.candidate.session_id,
        data: { tab: entry.previousTab, input: lastInputRef.current },
      })
    }
    clearUndo()
    const visibleTab = entry.visibleTab ?? entry.previousTab
    if (visibleTab !== tabRef.current || entry.originGen !== generation.current) return
    if (entry.undoPassed) {
      passedIdsRef.current.delete(entry.candidate.id)
      setPassedCount(passedIdsRef.current.size)
      if (visibleTab === entry.previousTab) {
        setItems((prev) => [entry.candidate, ...prev.filter((it) => it.id !== entry.candidate.id)])
        setActiveId(entry.candidate.id)
        setTriagedByTab((prev) => ({ ...prev, pending: Math.max(0, prev.pending - 1) }))
      }
      return
    }
    const targetStatus = entry.candidate.triage_status
    const undoPatch: CandidatePatch =
      targetStatus === 'kept'
        ? { triage_status: 'kept', confirm_publish: false }
        : { triage_status: targetStatus }
    const sameTab = visibleTab === entry.previousTab
    const undoTab = entry.previousTab === 'pending' || entry.previousTab === 'incomplete' ? entry.previousTab : null
    const countBack = (delta: number) => {
      if (undoTab) setTriagedByTab((prev) => ({ ...prev, [undoTab]: Math.max(0, prev[undoTab] + delta) }))
      if (entry.wasIncompleteDraft) setDeferredDraftsInPass((n) => Math.max(0, n + delta))
    }
    const sorted = entry.sorted ?? []
    if (entry.sortedState) entry.sortedState.cancelled = true
    if (entry.previousTab === 'pending') {
      // A clip taken back from DiverID earlier stays with the reviewer.
      const known = likenessRef.current?.data.clips.find((clip) => clip.id === entry.candidate.id)
      likenessLocal.current.set(entry.candidate.id, !known || known.state === 'pending' ? 'open' : 'manual')
    }
    if (sameTab) {
      // The clip comes back at once; the server catches up through the outbox.
      forgetRotation(entry.candidate.id)
      const back = [entry.candidate, ...sorted.flatMap((item) => (item.candidate ? [item.candidate] : []))]
      setItems((prev) => [...back, ...prev.filter((it) => !back.some((item) => item.id === it.id))])
      setActiveId(entry.candidate.id)
      countBack(-1 - sorted.length)
      if (entry.sortedState) entry.sortedState.restored = true
    }
    // What sorted itself because of this answer is undone with it, and stays with the reviewer.
    for (const item of sorted) {
      likenessLocal.current.set(item.id, 'manual')
      forgetRotation(item.id)
      // Only an automatic assignment is taken back: a name a reviewer gave since stays.
      heldSorts.current.delete(item.id)
      void entry.sortedState?.writes.get(item.id)?.then((landed) => (
        landed ? queuePatch(item.id, { triage_status: 'pending', auto_assigned: false, auto_op: entry.sortedState?.ops.get(item.id) }, 'undo') : undefined
      )).then((clip) => {
        // Someone named it since: it is theirs now, not back in this queue.
        if (!clip || (clip.triage_status === 'pending' && !clip.skipped_at) || !sameTab || !mountedRef.current || entry.originGen !== generation.current) return
        setItems((prev) => prev.filter((it) => it.id !== item.id))
        countBack(1)
      }).catch(() => undefined)
    }
    flushSorted()
    setPendingQueueActions((count) => count + 1)
    try {
      const restored = await queuePatch(entry.candidate.id, undoPatch, 'undo')
      if (!mountedRef.current || entry.originGen !== generation.current || visibleTab !== tabRef.current) return
      if (sameTab) {
        setItems((prev) => prev.map((it) => (it.id === restored.id ? restored : it)))
      } else {
        forgetRotation(restored.id)
        setSearch((previous) => {
          const next = new URLSearchParams(previous)
          if (entry.previousTab === 'pending') next.delete('tab')
          else next.set('tab', entry.previousTab)
          next.set('clip', String(restored.id))
          return next
        }, { replace: true })
        countBack(-1)
      }
      refreshSummary()
    } catch {
      if (!mountedRef.current || entry.originGen !== generation.current) return
      if (sameTab) {
        // The decision stands on the server: take the clip out again.
        setItems((prev) => prev.filter((it) => it.id !== entry.candidate.id))
        countBack(1)
      }
      setError(t('clipTriage.saveError'))
    } finally {
      if (mountedRef.current) setPendingQueueActions((count) => count - 1)
    }
  }, [undoEntry, clearUndo, queuePatch, refreshSummary, setSearch, t, forgetRotation])

  // Keyboard triage, scoped away from fields, modifiers and repeats. Assigning: letters type a
  // diver name (fuzzy), Enter assigns the highlighted one. Details: keys fill the first empty step.
  useEffect(() => {
    if (loading || !active) return
    const onKey = (e: KeyboardEvent) => {
      if (diverEditTarget) {
        if (e.key === 'Escape' && !e.isComposing) closeDiverEdit()
        return
      }
      if (e.repeat || e.altKey || e.isComposing) return
      const command = e.metaKey || e.ctrlKey
      lastInputRef.current = `key:${command ? 'cmd+' : ''}${
        keyDigit(e) != null ? 'digit' : isNameKey(e.key) ? 'letter' : e.key === ' ' ? 'Space' : e.key}`
      if (expandedPlayer && e.key === 'Escape' && !command) {
        e.preventDefault()
        setExpandedPlayer(false)
        return
      }
      if (expandedPlayer && e.code !== 'Space') return
      const { isFormControl, isCodeInput, isInteractive } = isInteractiveTarget(e.target)
      if (isFormControl) {
        // AZERTY's unshifted top row types symbols: a physical digit still enters its digit,
        // at the caret. Navigation keys, composition and command shortcuts stay native.
        if (isCodeInput && !command && !e.altKey && !e.isComposing) {
          const digit = keyDigit(e)
          if (digit != null && e.key !== digit && e.key.length === 1) {
            e.preventDefault()
            const input = e.target instanceof HTMLInputElement ? e.target : null
            if (input) {
              const start = input.selectionStart ?? input.value.length
              const end = input.selectionEnd ?? start
              const max = input.maxLength < 0 ? Number.POSITIVE_INFINITY : input.maxLength
              const next = `${input.value.slice(0, start)}${digit}${input.value.slice(end)}`
              if (next.length <= max) {
                applyCode(next)
                // React resets the caret when it commits the controlled value; restore it after the digit.
                requestAnimationFrame(() => {
                  if (document.activeElement === input && input.value === next.toUpperCase()) {
                    input.setSelectionRange(start + 1, start + 1)
                  }
                })
              }
            }
            return
          }
        }
        const plainEnter = isCodeInput && !command && !e.defaultPrevented && e.key === 'Enter' && !e.shiftKey
        if (plainEnter && isCompleteDraft) {
          e.preventDefault()
          void commitKeep()
        } else if (plainEnter && suggestedCode) {
          e.preventDefault()
          applyCode(suggestedCode)
        } else if (e.key === 'Escape' && e.target === noteInputRef.current) {
          noteInputRef.current?.blur()
        }
        return
      }
      if (command) {
        if (e.shiftKey) return
        if (e.key === 'Backspace' && !editingRecent && !selfTriage) {
          e.preventDefault()
          void commitReject()
        } else if ((e.key === 'z' || e.key === 'Z') && undoEntry) {
          e.preventDefault()
          void handleUndo()
        }
        return
      }
      // Shift held on its own shows the whole clip; a Shift used for a capital letter never does.
      window.clearTimeout(peekTimer.current)
      if (e.key === 'Shift') {
        peekTimer.current = window.setTimeout(() => {
          clipStatsRef.current.peeks += 1
          setPeekFull(true)
        }, PEEK_DELAY_MS)
        return
      }
      // A focused button keeps its own Enter, Space and arrows; letters and digits still drive triage.
      if (isInteractive && (e.key === 'Enter' || e.code === 'Space' || e.key.startsWith('Arrow'))) return
      const digit = keyDigit(e)

      if (e.code === 'Space') {
        e.preventDefault()
        togglePlayPause()
        return
      }

      if (tab === 'pending') {
        if (digit == null && isNameKey(e.key)) {
          e.preventDefault()
          setTyped((value) => (value + e.key).slice(0, 40))
          setTypedFocus(0)
          clipStatsRef.current.letters += 1
          return
        }
        if (typed) {
          const picked = digit != null ? typedMatches[Number(digit) - 1] : undefined
          if (e.key === 'Backspace') {
            setTyped((value) => value.slice(0, -1))
            setTypedFocus(0)
          } else if (e.key === 'Escape') {
            setTyped('')
          } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            if (!typedMatches.length) return
            const step = e.key === 'ArrowDown' ? 1 : -1
            setTypedFocus((index) => (index + step + typedMatches.length) % typedMatches.length)
          } else if (e.key === 'Enter') {
            const target = typedMatches[typedFocus]
            if (target) pickTyped(target)
            else {
              // Nothing matches: open the full search, seeded, where a new diver can be created.
              setPickerSeed(typed)
              setTyped('')
              setShowDiverSearch(true)
            }
          } else if (picked) {
            pickTyped(picked)
          } else return
          e.preventDefault()
          return
        }
        if (e.key === 'ArrowRight') {
          e.preventDefault()
          void commitSkip()
        } else if (e.key === 'Enter' && draftRef.current?.diver_id != null) {
          e.preventDefault()
          void commitKeep()
        } else if (e.key === 'Enter' && singleOwnDiver && divers[0]) {
          e.preventDefault()
          void commitKeep(divers[0])
        } else if (e.key === 'Enter' && likelyDiver) {
          e.preventDefault()
          pickTyped(likelyDiver)
        } else if (digit != null && digit !== '0') {
          const picked = quickDivers[Number(digit) - 1]
          if (picked) {
            e.preventDefault()
            handleDiverChipClick(picked)
          }
        }
        return
      }

      const step = detailStepRef.current
      const letter = e.key.toUpperCase()
      if (step === 'apparatus' && platformPrefix) {
        if (digit != null && PLATFORM_KEYS[digit]) {
          e.preventDefault()
          setPlatformPrefix(false)
          applyApparatus(PLATFORM_KEYS[digit])
          return
        }
        if (letter === 'P' || e.key === 'Escape' || e.key === 'Backspace') {
          e.preventDefault()
          setPlatformPrefix(false)
          return
        }
        setPlatformPrefix(false)
      }
      if (!editingRecent && !selfTriage && letter === 'X') {
        e.preventDefault()
        void commitReject()
      } else if (letter === 'Z' && undoEntry) {
        e.preventDefault()
        void handleUndo()
      } else if (letter === 'N') {
        e.preventDefault()
        noteInputRef.current?.focus()
      } else if (e.key === 'Backspace') {
        e.preventDefault()
        stepBack()
      } else if (step === 'code' && (digit != null || /^[A-D]$/.test(letter))) {
        // Typing a code anywhere lands in the code field.
        e.preventDefault()
        codeInputRef.current?.focus()
        applyCode((draftRef.current?.dive_code ?? '') + (digit ?? letter))
      } else if (step === 'apparatus' && letter === 'P') {
        e.preventDefault()
        setPlatformPrefix(true)
      } else if (step === 'apparatus' && digit != null && APPARATUS_KEYS[digit]) {
        e.preventDefault()
        applyApparatus(APPARATUS_KEYS[digit])
      } else if (step === 'apparatus' && e.key === 'Enter' && suggestedApparatus) {
        e.preventDefault()
        applyApparatus(suggestedApparatus)
      } else if ((LETTERS as readonly string[]).includes(letter) && step && step !== 'code' && step !== 'apparatus') {
        e.preventDefault()
        applyRating(ratingSlot, letter)
      } else if (e.key === 'Enter' && draftRef.current?.diver_id != null) {
        e.preventDefault()
        void commitKeep()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

  useEffect(() => {
    const endPeek = (e: Event) => {
      if (e instanceof KeyboardEvent && e.key !== 'Shift') return
      window.clearTimeout(peekTimer.current)
      setPeekFull(false)
    }
    window.addEventListener('keyup', endPeek)
    window.addEventListener('blur', endPeek)
    return () => {
      window.removeEventListener('keyup', endPeek)
      window.removeEventListener('blur', endPeek)
      window.clearTimeout(peekTimer.current)
    }
  }, [])

  useEffect(() => {
    setPlatformPrefix(false)
  }, [activeCandidateId, detailStep, tab])

  useEffect(() => {
    setTriagedByTab({ pending: 0, incomplete: 0 })
    setDeferredDraftsInPass(0)
  }, [sessionFilter])

  useEffect(() => {
    setDeferredDraftsInPass(0)
  }, [diverFilter, tab])

  useEffect(() => {
    // Another diver's queue starts its own pass.
    setTriagedByTab((prev) => (prev.incomplete ? { ...prev, incomplete: 0 } : prev))
  }, [diverFilter])

  useEffect(() => {
    if (!editingDetails || isMobile || detailStepRef.current !== 'code') return
    codeInputRef.current?.focus({ preventScroll: true })
  }, [activeCandidateId, editingDetails, isMobile])

  const setTab = useCallback(async (nextTab: TabKey, clipId?: number, automatic = false) => {
    const intent = ++navigationIntent.current
    const opGen = generation.current
    flushAutosave()
    if (!automatic) clearUndo()
    setShowDiverFilter(false)
    setTyped('')
    if (tab === 'pending' && nextTab === 'incomplete' && candidateChainsRef.current.size) {
      // Assignments that reach the server in time show up in the details queue; never block on a dead link.
      await Promise.race([Promise.all(candidateChainsRef.current.values()), new Promise((resolve) => setTimeout(resolve, 3_000))])
      if (!mountedRef.current || intent !== navigationIntent.current || opGen !== generation.current) return
    }
    automaticTabRef.current = automatic ? nextTab : null
    setSearch((prev) => {
      const next = new URLSearchParams(prev)
      if (nextTab === 'pending') next.delete('tab')
      else next.set('tab', nextTab)
      if (clipId != null) {
        next.delete('diver')
        next.set('clip', String(clipId))
      } else next.delete('clip')
      return next
    }, { replace: true })
  }, [tab, clearUndo, flushAutosave, setSearch])

  useEffect(() => {
    if (tab === 'recent' || loadedQueueScope !== queueScope || !hasAccess
      || loading || loadingMore || hasMore || items.length || pendingQueueActions || error) return
    if (selfTriage && tab === 'pending' && passedCount > 0) return
    void setTab(tab === 'pending' ? 'incomplete' : 'recent', undefined, true)
  }, [tab, loadedQueueScope, queueScope, hasAccess, selfTriage, passedCount, loading, loadingMore, hasMore, items.length, pendingQueueActions, error, setTab])

  const loadMoreSessions = useCallback(async () => {
    if (!sessionsHasMore || sessionsNextOffset == null || loadingMoreSessions) return
    setLoadingMoreSessions(true)
    try {
      const page = await listClipTriageSessions({ limit: 50, offset: sessionsNextOffset })
      if (!mountedRef.current) return
      setSessionsList((prev) => {
        const seen = new Set(prev.map((s) => s.session_id))
        return [...prev, ...page.items.filter((s) => !seen.has(s.session_id))]
      })
      setSessionsHasMore(Boolean(page.has_more))
      setSessionsNextOffset(page.next_offset ?? null)
    } catch {
      // Non-critical; user can retry.
    } finally {
      if (mountedRef.current) setLoadingMoreSessions(false)
    }
  }, [sessionsHasMore, sessionsNextOffset, loadingMoreSessions])

  const setSessionId = (id: string) => {
    navigationIntent.current++
    flushAutosave()
    clearUndo()
    setSearch((prev) => {
      const next = new URLSearchParams(prev)
      if (id) next.set('session', id)
      else next.delete('session')
      next.delete('clip')
      return next
    }, { replace: true })
  }

  // Two divers' letters are never blended into one score; each shows on its own slot.
  const previewScore = draft?.firstRating && !isSynchro
    ? performanceScore10(draft.firstRating, draft.firstRating, draft.secondRating)
    : null

  const activeSessionCounts = sessionFilter != null
    ? sessionsList.find((session) => session.session_id === sessionFilter) ?? null
    : null
  const { done: activeTabDone, total: totalWork } = queueProgress({
    tab,
    triaged: triagedByTab,
    deferred: deferredDraftsInPass,
    scopeTotal,
    sessionCounts: activeSessionCounts,
    summary,
    diverFiltered: diverFilter != null,
    loadedItems: items.length,
  })
  const showProgress = !editingRecent && (tab === 'pending' || tab === 'incomplete') && totalWork > 0
  const reviewProgress = showProgress && (
    <ProgressMeter
      className="triage-review-progress"
      label={t('clipTriage.progressCount', { done: activeTabDone, total: totalWork })}
      value={activeTabDone / totalWork}
      etaKind="review"
      etaSeconds={!selfTriage && loadedQueueScope === queueScope && (!diverFilter || scopeTotal?.tab === tab)
        ? estimateReviewSeconds(tab, totalWork - activeTabDone, isMobile, reviewPace) : null}
    />
  )

  const waitingDecisions = outbox?.decidedIds().size ?? 0
  const syncChip = waitingDecisions > 0 && (!online || outbox!.pending().some((op) => op.attempts > 1 || Date.now() - op.createdAt > 4_000)) ? (
    <p className="triage-sync-chip" role="status">
      <CloudOff size={13} aria-hidden />
      {t('clipTriage.syncPending', { count: waitingDecisions })}
    </p>
  ) : null

  const showEditor = !loading && (tab !== 'recent' || editingRecent) && Boolean(active && draft)
  // An empty queue normally moves on to the next tab (effect above). When that move is held back
  // (decisions still sending), say the queue is done instead of spinning.
  const queueEmpty = tab !== 'recent' && loadedQueueScope === queueScope && !loading && !loadingMore && !hasMore
    && items.length === 0 && !error && (Boolean(pendingQueueActions) || (selfTriage && tab === 'pending' && passedCount > 0))
  const showMobileFullscreen = Boolean(isMobile && (!summary || hasAccess) && showEditor)
  const hideBottomNav = Boolean(isMobile && (!summary || hasAccess) && (showEditor || selfTriage))
  const mobileViewport = useMobileViewport()
  const keyboardOpen = showMobileFullscreen && mobileViewport.editing && window.innerHeight - mobileViewport.height > 150

  useBottomAction(hideBottomNav)

  useEffect(() => {
    if (!showEditor && !expandedPlayer) return
    const prevOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.body.style.overflow = prevOverflow
    }
  }, [showEditor, expandedPlayer])

  if (loading && !summary) return <PageLoading />

  if (summary && !hasAccess) {
    return (
      <div className="app-panel mx-auto max-w-lg py-10 text-center">
        <p className="text-app-muted">{t('clipTriage.noAccess')}</p>
        <Link to="/dives" className="touch-target mt-4 inline-flex items-center border border-app-accent px-4 text-sm text-app-accent">
          {t('notFound.backToLibrary')}
        </Link>
      </div>
    )
  }

  const invalidCode = Boolean(codeClean && !codeValid)
  const backTarget = selfTriage && sessionFilter != null ? `/sessions/shared/${sessionFilter}` : '/dives'
  const backLabel = selfTriage && sessionFilter != null ? t('clipTriage.selfTriage.backToSession') : t('notFound.backToLibrary')
  const keepButtonLabel = editingDetails
    ? t(invalidCode ? 'clipTriage.fixCode' : editingRecent ? 'diveManagement.saveChanges' : isCompleteDraft ? 'clipTriage.publishNow' : selfTriage ? 'clipTriage.selfTriage.save' : 'clipTriage.saveDraft')
    : selfTriage && singleOwnDiver
      ? t('clipTriage.selfTriage.mine')
      : t('clipTriage.keepAssignment')
  const isCommitting = active != null && inFlightRemovedRef.current.has(active.id)
  const canSubmitSingleMine = Boolean(selfTriage && tab === 'pending' && singleOwnDiver && divers[0])
  const keepDisabled = (!canAssign && !canSubmitSingleMine) || isCommitting || Boolean(diverEditTarget) || (editingPublished && !isCompleteDraft && !invalidCode)
  const isTrimmed = Boolean(
    active && draft && (
      Math.abs(draft.trimmed_start_s - active.start_s) > 0.05 ||
      Math.abs(draft.trimmed_end_s - active.end_s) > 0.05
    ),
  )

  const toggleSound = () => {
    const next = !muted
    const el = videoRef.current
    if (el) {
      const resume = !next && !el.paused
      // WebKit requires the audible transition to happen in the tap handler.
      el.muted = next
      if (resume) playVideo(el)
    }
    setMuted(next)
  }
  const onVideoMetadata = ({ currentTarget }: React.SyntheticEvent<HTMLVideoElement>) => {
    initializeVideo(currentTarget)
  }
  const expandLabel = t(expandedPlayer ? 'clipTriage.exitFullscreen' : 'clipTriage.fullscreen')
  const expandIcon = expandedPlayer ? <Minimize2 size={18} aria-hidden /> : <Maximize2 size={18} aria-hidden />

  const assignedIds = [draft?.diver_id, ...(draft?.other_diver_ids ?? [])]
    .filter((id): id is number => id != null)
  const primaryName = selectedDiverObj?.display_name || active?.diver_name
  const partnerId = draft?.other_diver_ids[0]
  const partnerName = roster.find((diver) => diver.id === partnerId)?.display_name || active?.sync_partner_name
  const assignedNames = [primaryName, partnerName].filter(Boolean).join(' + ')
  const diverNameButton = canEditDiver && active ? (
    <button
      ref={diverEditButtonRef}
      type="button"
      className="triage-diver-edit-button"
      aria-label={t('clipTriage.changeDiver', { name: assignedNames })}
      aria-expanded={Boolean(diverEditTarget)}
      disabled={isCommitting}
      onClick={() => {
        if (diverEditTarget) closeDiverEdit()
        else {
          setExpandedPlayer(false)
          setDiverEdit({ clipId: active.id, target: 'primary' })
          if (mobileDockRef.current) mobileDockRef.current.scrollTop = 0
        }
      }}
    >
      <span>
        {assignedNames || t('clipTriage.unassigned')}
        {active.auto_assigned && draft?.diver_id === active.diver_id ? ` · ${t('clipTriage.autoAssigned')}` : ''}
        {/* The step bar autosaves quietly; only a failure is worth the room. */}
        {showMobileFullscreen && saveState === 'saving' && !journeyOn ? ` · ${t('clipTriage.saving')}` : ''}
        {showMobileFullscreen && saveState === 'error' ? ` · ${t('clipTriage.saveErrorShort')}` : ''}
      </span>
      <Pencil size={14} aria-hidden />
    </button>
  ) : null

  const diverEditor = active && draft && diverEditTarget ? (
    <div className="triage-diver-editor">
      {partnerId != null && (
        <div className="triage-mode-seg triage-diver-editor-target" role="group" aria-label={t('clipTriage.diver')}>
          <button type="button" aria-pressed={diverEditTarget === 'primary'}
            onClick={() => setDiverEdit({ clipId: active.id, target: 'primary' })}>{primaryName}</button>
          <button type="button" aria-pressed={diverEditTarget === 'partner'}
            onClick={() => setDiverEdit({ clipId: active.id, target: 'partner' })}>{partnerName}</button>
        </div>
      )}
      <TriageDiverPicker
        key={`${active.id}:${diverEditTarget}`}
        roster={roster}
        sessionId={active.session_id}
        excludeDiverId={diverEditTarget === 'primary' ? partnerId : draft.diver_id ?? undefined}
        onPick={(diver) => {
          rememberDiver(diver)
          updateDraft(diverEditTarget === 'primary' ? { diver_id: diver.id } : { other_diver_ids: [diver.id] })
          closeDiverEdit()
        }}
        onClose={closeDiverEdit}
      />
      <button type="button" className="triage-ctrl-btn triage-diver-editor-close"
        aria-label={t('common.cancel')} onClick={closeDiverEdit}>
        <X size={18} aria-hidden />
      </button>
    </div>
  ) : null
  const selectedPills = assignedIds.map((id) => roster.find((diver) => diver.id === id))
    .filter((diver): diver is TriageDiver => diver !== undefined)
  const assignmentPills = Array.from(new Map(
    [...quickDivers, ...selectedPills]
      .map((diver) => [diver.id, diver]),
  ).values())
  const setAssignmentMode = (mode: AssignMode) => {
    if (!draft) return
    // Express only acts in solo, so the bar keeps it on for the next solo clip.
    if (mode !== 'solo' && !assignBarOn) setExpressMode(false)
    updateDraft({
      assignment_mode: mode,
      other_diver_ids: mode === 'solo' ? [] : draft.other_diver_ids.slice(0, mode === 'synchro' ? 1 : MAX_ASSIGNED_DIVERS - 1),
    })
  }
  const assignmentNode = tab === 'pending' && active && draft && !singleOwnDiver ? (
    <div className="triage-assignment">
      {!singleOwnDiver && (
        <div className={showMobileFullscreen ? 'triage-assignment-modes' : 'triage-assignment-modes triage-panel-only'} role="group" aria-label={t('clipTriage.assignmentMode')}>
          {(['solo', 'multiple', 'synchro'] as const).map((mode) => (
            <button
              key={mode}
              type="button"
              className="triage-seg-btn"
              aria-pressed={draft.assignment_mode === mode}
              onClick={() => setAssignmentMode(mode)}
            >
              {t(`clipTriage.assignment_${mode}`)}
            </button>
          ))}
        </div>
      )}
      {typed && (
        <p className="triage-typeahead" role="status">
          <span className="triage-typeahead-query">{typed}</span>
          {!typedMatches.length && <span>{t('clipTriage.noDiverMatch')}</span>}
        </p>
      )}
      <div ref={diverStripRef} className="triage-diver-chips" role="group" aria-label={t('clipTriage.diver')}>
        {(typed ? typedMatches : showDiverSearch ? selectedPills : assignmentPills).map((diver, index) => {
          const selected = assignedIds.includes(diver.id)
          const key = typed ? index : showDiverSearch ? -1 : quickDivers.indexOf(diver)
          return (
            <button
              key={diver.id}
              type="button"
              className="triage-diver-chip"
              aria-pressed={selected}
              data-highlighted={(typed ? index === typedFocus : likelyDiver?.id === diver.id) ? 'true' : undefined}
              disabled={!selected && assignedIds.length >= (draft.assignment_mode === 'synchro' ? 2 : MAX_ASSIGNED_DIVERS)}
              onClick={() => (typed ? pickTyped(diver) : handleDiverChipClick(diver))}
            >
              {!showMobileFullscreen && key >= 0 && key < 6 && <span className="triage-chip-key" aria-hidden>{key + 1}</span>}
              {diver.display_name}
            </button>
          )
        })}
      </div>
      {!singleOwnDiver && (
        <button
          type="button"
          className="triage-diver-chip triage-other-diver"
          aria-expanded={showDiverSearch}
          onClick={() => {
            setPickerSeed('')
            setShowDiverSearch((value) => !value)
          }}
        >
          {showDiverSearch ? t('clipTriage.closeSearch') : `+ ${t('clipTriage.otherDiver')}`}
        </button>
      )}
      {!singleOwnDiver && showDiverSearch && (
        <TriageDiverPicker
          key={active.id}
          initialQuery={pickerSeed}
          roster={roster}
          sessionId={sessionFilter}
          canCreate={canCreateDiver}
          onPick={handleDiverChipClick}
          onClose={() => setShowDiverSearch(false)}
        />
      )}
      {draft.assignment_mode !== 'solo' && assignedIds.length < 2 && (
        <p className="triage-panel-only text-xs text-app-muted">
          {t(draft.assignment_mode === 'synchro' ? 'clipTriage.chooseSynchroDivers' : 'clipTriage.chooseTwoDivers')}
        </p>
      )}
    </div>
  ) : null

  const setReviewFilters = (id: number | null, order: 'diver' | 'chronological') => {
    flushAutosave()
    setShowDiverFilter(false)
    setSearch((previous) => {
      const next = new URLSearchParams(previous)
      next.delete('clip')
      if (id == null) next.delete('diver')
      else next.set('diver', String(id))
      if (order === 'diver') next.delete('order')
      else next.set('order', order)
      return next
    }, { replace: true })
  }
  const filterName = roster.find(({ id }) => id === diverFilter)?.display_name
    ?? (items[0]?.diver_id === diverFilter ? items[0]?.diver_name : items[0]?.sync_partner_name)
    ?? (filterDiver?.id === diverFilter ? filterDiver.display_name : null)
  const reviewControls = tab === 'incomplete' && !singleOwnDiver ? (
    <div className="triage-review-controls" ref={reviewControlsRef}>
      <div>
        <button
          type="button"
          className="triage-diver-chip"
          aria-expanded={showDiverFilter}
          onClick={() => setShowDiverFilter((value) => !value)}
        >
          {diverFilter == null ? t('clipTriage.filterDiver') : (filterName || t('clipTriage.filterDiver'))}
        </button>
        {diverFilter != null && (
          <button
            type="button"
            className="touch-target px-2"
            aria-label={t('clipTriage.clearDiverFilter')}
            onClick={() => setReviewFilters(null, grouping)}
          >
            <X size={16} aria-hidden />
          </button>
        )}
        <select
          className="app-input min-h-[40px] text-sm"
          aria-label={t('clipTriage.reviewOrder')}
          value={grouping}
          onChange={(event) => setReviewFilters(diverFilter, event.target.value === 'chronological' ? 'chronological' : 'diver')}
        >
          <option value="diver">{t('clipTriage.groupByDiver')}</option>
          <option value="chronological">{t('clipTriage.chronological')}</option>
        </select>
      </div>
      {showDiverFilter && (
        <TriageDiverPicker
          roster={roster}
          sessionId={sessionFilter}
          onPick={(diver) => {
            setFilterDiver(diver)
            setReviewFilters(diver.id, grouping)
          }}
          onClose={() => setShowDiverFilter(false)}
        />
      )}
    </div>
  ) : null

  const recentCodes = Array.from(new Set([
    ...(suggestedCode ? [suggestedCode] : []),
    ...recents.codes.filter((item) => item.diverIds.some((id) => assignedIds.includes(id))).map((item) => item.code),
    ...items.filter((item) => item.diver_id != null && assignedIds.includes(item.diver_id)).map((item) => item.dive_code),
    ...recents.codes.map((item) => item.code),
    ...items.map((item) => item.dive_code),
  ].filter((code): code is string => Boolean(code && CODE_RE.test(code)))))
  const applyCode = (code: string) => {
    const normalized = code.toUpperCase()
    const complete = CODE_RE.test(normalized)
    updateDraft(
      { dive_code: normalized },
      normalized === '' ? { dive_code: null } : complete ? { dive_code: normalized } : undefined,
    )
    if (complete && !codeValid) logTriage('detail_field', { field: 'code', suggested: normalized === suggestedCode })
    // A valid code is finished. Release focus for the next desktop shortcut or mobile tap.
    if (complete && !codeValid && document.activeElement === codeInputRef.current) {
      codeInputRef.current?.blur()
    }
  }

  const primaryDiverName = selectedDiverObj?.display_name ?? active?.diver_name ?? t('clipTriage.synchroDiver1')
  const partnerDiverName = (
    draft?.other_diver_ids[0] != null
      ? roster.find((d) => d.id === draft.other_diver_ids[0])?.display_name
      : null
  ) ?? active?.sync_partner_name ?? t('clipTriage.synchroDiver2')

  const toggleModifier = (code: ClipModifier) => {
    const current = draftRef.current
    if (!current) return
    const next = current.modifiers.includes(code)
      ? current.modifiers.filter((item) => item !== code)
      : TRIAGE_MODIFIERS.filter((item) => item === code || current.modifiers.includes(item))
    logTriage('detail_field', { field: 'modifiers', value: next.join(',') || null })
    updateDraft({ modifiers: next }, { modifiers: next })
  }

  const ratingEditor = draft && (
    <div
      className="triage-rating-editor"
      data-synchro={isSynchro ? 'true' : undefined}
      role="group"
      aria-label={t('diveManagement.rating')}
    >
      <div className="triage-rating-slots">
        {([1, 2] as const).map((slot) => {
          const rating = slot === 1 ? draft.firstRating : draft.secondRating
          const diverLabel = slot === 1 ? primaryDiverName : partnerDiverName
          const label = isSynchro
            ? t('clipTriage.synchroRatingFor', { name: diverLabel })
            : t(slot === 1 ? 'clipTriage.firstRating' : 'clipTriage.secondRating')
          return (
            <button
              key={slot}
              type="button"
              className="triage-seg-btn"
              aria-label={rating ? `${label} ${rating}` : label}
              aria-pressed={ratingSlot === slot}
              disabled={slot === 2 && !draft.firstRating}
              onClick={() => setRatingSlotOverride(slot)}
            >
              {isSynchro
                ? <span className="triage-rating-slot-name">{diverLabel}</span>
                : <span className="triage-rating-slot-number">{slot}</span>}
              <strong>{rating ?? (slot === 2 && !isSynchro ? '+' : '–')}</strong>
            </button>
          )
        })}
      </div>
      <div className="triage-letters">
        {LETTERS.map((letter) => {
          const selected = letter === (ratingSlot === 1 ? draft.firstRating : draft.secondRating)
          return (
            <button
              key={letter}
              type="button"
              className={`triage-letter is-${letter}`}
              aria-pressed={selected}
              title={performanceLabel(letter)}
              onClick={() => {
                if (selected && ratingSlot === 1 && draft.secondRating) {
                  setRatingSlotOverride(null)
                  return
                }
                applyRating(ratingSlot, selected ? null : letter)
              }}
            >
              {letter}
            </button>
          )
        })}
      </div>
    </div>
  )

  const depositBarNode = !editingPublished && selectedDiverObj && draft ? (
        <div className="triage-deposit-bar">
          {selectedDiverObj.is_own ? (
            <>
              <span>{t('clipTriage.ownProfile')}</span>
              <button
                type="button"
                className="font-semibold text-app-accent"
                onClick={() => {
                  const nextVis = draft.visibility === 'public' ? 'private' : 'public'
                  updateDraft({ visibility: nextVis }, { visibility: nextVis })
                }}
              >
                {draft.visibility === 'public' ? t('clipTriage.visibilityPublic') : t('clipTriage.visibilityPrivate')}
              </button>
            </>
          ) : (
            <>
              <span>{t('clipTriage.depositFor', { name: selectedDiverObj.display_name })}</span>
              {selectedDiverObj.has_account && <span className="font-semibold text-app-accent">{t('clipTriage.emailHeld')}</span>}
            </>
          )}
        </div>
  ) : null

  const apparatusShortcut = detailStep === 'apparatus' ? suggestedApparatus : null

  const metadataFieldsNode = active && draft ? (
    <fieldset className="triage-detail-fields" disabled={isCommitting} data-step={showMobileFullscreen ? undefined : detailStep ?? undefined}>
      {!showMobileFullscreen && <div className="triage-detail-head">
        <h2 className="triage-detail-diver">{diverNameButton ?? (assignedNames || t('clipTriage.unassigned'))}</h2>
      </div>}
      {diverEditor ?? <>
      <div className="triage-detail-code">
        <TriageAutocomplete
          key={active.id}
          label={t('deposits.code')}
          placeholder="103B"
          maxLength={5}
          inputRef={codeInputRef}
          value={draft.dive_code}
          options={codeClean ? recentCodes.filter((code) => code.startsWith(codeClean) && code !== codeClean)
            .slice(0, 6).map((code) => ({ id: code, label: code })) : []}
          onChange={applyCode}
          onPick={applyCode}
          inputProps={{
            'data-triage-code': 'true',
            className: 'app-input w-full font-mono font-semibold uppercase',
            'aria-invalid': invalidCode,
            'aria-describedby': invalidCode ? codeErrorId : undefined,
          }}
        />
        <select
          className="app-input triage-apparatus-select"
          aria-label={t('clipTriage.apparatusAndHeight')}
          value={draft.platform_type && draft.height ? `${draft.platform_type}:${draft.height}` : ''}
          onChange={(event) => {
            const [platform_type, height] = event.target.value.split(':')
            applyApparatus(platform_type === 'springboard' || platform_type === 'platform' ? { platform_type, height } : null)
            if (!showMobileFullscreen) event.currentTarget.blur()
          }}
        >
          <option value="">{t(showMobileFullscreen ? 'clipTriage.apparatusShort' : 'clipTriage.apparatusAndHeight')}</option>
          {APPARATUSES.map((type) => (
            <optgroup key={type} label={t(`clipTriage.${type}`)}>
              {(type === 'springboard' ? HEIGHTS.slice(0, 2) : HEIGHTS).map((height) => (
                <option key={height} value={`${type}:${height}`}>{t(`clipTriage.${type}`)} {height}</option>
              ))}
            </optgroup>
          ))}
        </select>
        {invalidCode && (
          <p id={codeErrorId} className="triage-code-error">{t('clipTriage.invalidCode')}</p>
        )}
        {apparatusShortcut ? (
          <div className="triage-code-recents">
            <button
              type="button"
              className="triage-seg-btn"
              data-highlighted="true"
              onClick={() => applyApparatus(apparatusShortcut)}
            >
              {!showMobileFullscreen && <span className="triage-chip-key">{t('clipTriage.kbdEnter')}</span>}
              <span>{t(`clipTriage.${apparatusShortcut.platform_type}`)} {apparatusShortcut.height}</span>
            </button>
          </div>
        ) : recentCodes.length > 0 && (
          <div className="triage-code-recents" role="group" aria-label={t('clipTriage.recentCodes')}>
            {recentCodes.slice(0, 5).map((code) => (
              <button
                key={code}
                type="button"
                className="triage-seg-btn font-mono"
                aria-pressed={code === codeClean}
                data-highlighted={code === suggestedCode ? 'true' : undefined}
                onClick={() => applyCode(code)}
              >
                {code}
              </button>
            ))}
          </div>
        )}
      </div>
      {ratingEditor}

      <div className="triage-modifiers-row">
        <div className="triage-modifiers" role="group" aria-label={t('analysis.modifiers')}>
          {TRIAGE_MODIFIERS.map((code) => {
            const activeMod = draft.modifiers.includes(code)
            const name = t(`dives.modifierNames.${code}`)
            return (
              <button
                key={code}
                type="button"
                className="triage-modifier-pill"
                aria-pressed={activeMod}
                aria-label={`${code} — ${name}`}
                title={name}
                onClick={() => toggleModifier(code)}
              >
                {code}
              </button>
            )
          })}
        </div>
        {previewScore != null && (
          <p className="text-xs text-app-muted">
            <strong className="text-app-text">{performanceLabel(gradeForScore(previewScore))}</strong>
          </p>
        )}
      </div>

      <textarea
        ref={noteInputRef}
        rows={2}
        maxLength={2000}
        className="app-input w-full text-sm"
        placeholder={t('clipTriage.notePlaceholder')}
        aria-label={t('deposits.note')}
        value={draft.notes}
        onChange={(e) => updateDraft({ notes: e.target.value }, { notes: e.target.value || null })}
      />

      {depositBarNode}
      </>}
    </fieldset>
  ) : null

  const setJourneyLayout = (on: boolean) => {
    try { window.localStorage.setItem(JOURNEY_STORAGE_KEY, on ? 'cards' : 'classic') } catch { /* Preference only. */ }
    logTriage('journey_layout', { layout: on ? 'cards' : 'classic' })
    setJourneyPref(on)
  }
  const setStepBarLayout = (layout: 'overlay' | 'docked') => {
    try { window.localStorage.setItem(STEPBAR_STORAGE_KEY, layout) } catch { /* Preference only. */ }
    logTriage('journey_layout', { layout })
    setJourneyLayoutState(layout)
  }
  const journeyCard: JourneyCard = journeyCardOverride ?? (detailStep === 'code' || detailStep === 'apparatus' ? detailStep : 'rating')
  const journeyRecap: { card: JourneyCard; label: string }[] = !draft ? [] : [
    ...(codeValid && journeyCard !== 'code' ? [{ card: 'code' as const, label: codeClean }] : []),
    ...(draft.height && draft.platform_type && journeyCard !== 'apparatus'
      ? [{ card: 'apparatus' as const, label: `${t(`clipTriage.journey.short.${draft.platform_type}`)} ${draft.height}` }] : []),
    ...(draft.firstRating && journeyCard !== 'rating'
      ? [{ card: 'rating' as const, label: [draft.firstRating, draft.secondRating].filter(Boolean).join('/') }] : []),
  ]
  const journeyRatingTitle = isSynchro
    ? t('clipTriage.synchroRatingFor', { name: ratingSlot === 1 ? primaryDiverName : partnerDiverName })
    : t(ratingSlot === 1 ? 'clipTriage.journey.phase1' : 'clipTriage.journey.phase2')
  const journeyNode = !journeyOn || !active || !draft ? null : (
    <TriageJourney
      key={`steps-${active.id}`}
      card={journeyCard}
      disabled={isCommitting}
      recap={journeyRecap}
      onCard={(card) => {
        logTriage('journey_card', { card, action: 'revisit' })
        setJourneyCardOverride(card)
      }}
      code={draft.dive_code.toUpperCase()}
      codeError={invalidCode}
      codeChoices={recentCodes.slice(0, 3).map((code) => ({ code, suggested: code === suggestedCode }))}
      onCode={(code) => {
        applyCode(code)
        if (CODE_RE.test(code.toUpperCase())) setJourneyCardOverride(null)
      }}
      apparatus={draft.height && draft.platform_type ? { platform_type: draft.platform_type, height: draft.height } : null}
      suggestedApparatus={suggestedApparatus}
      onApparatus={(value) => {
        applyApparatus(value)
        setJourneyCardOverride(null)
      }}
      rating={{
        title: journeyRatingTitle,
        slots: ([1, 2] as const).map((slot) => ({
          slot,
          label: isSynchro
            ? (slot === 1 ? primaryDiverName : partnerDiverName) ?? ''
            : t(slot === 1 ? 'clipTriage.journey.phase1Short' : 'clipTriage.journey.phase2Short'),
          value: (slot === 1 ? draft.firstRating : draft.secondRating) ?? null,
          active: ratingSlot === slot,
          disabled: slot === 2 && !draft.firstRating,
          onSelect: () => setRatingSlotOverride(slot),
        })),
        selected: (ratingSlot === 1 ? draft.firstRating : draft.secondRating) ?? null,
        complete: hasRequiredRating && codeValid && Boolean(draft.height && draft.platform_type),
        onLetter: (letter) => {
          const selected = letter === (ratingSlot === 1 ? draft.firstRating : draft.secondRating)
          applyRating(ratingSlot, selected ? null : letter)
          setJourneyCardOverride(null)
        },
      }}
      visibility={!editingPublished && selectedDiverObj?.is_own ? {
        value: draft.visibility === 'public' ? 'public' : 'private',
        onToggle: () => {
          const nextVis = draft.visibility === 'public' ? 'private' : 'public'
          updateDraft({ visibility: nextVis }, { visibility: nextVis })
        },
      } : null}
      modifiers={{ all: TRIAGE_MODIFIERS, selected: draft.modifiers, onToggle: toggleModifier }}
      note={{
        value: draft.notes,
        onChange: (value) => updateDraft({ notes: value }, { notes: value || null }),
        onDone: () => undefined,
      }}
      onPublish={() => void commitKeep()}
      onLater={() => void commitKeep()}
      onReject={() => void commitReject()}
      hideReject={selfTriage}
      secondaryAction={selfTriage && tab === 'incomplete' ? {
        label: t('clipTriage.selfTriage.notMine'),
        onAction: () => void commitReturnToSkipped(),
      } : undefined}
    />
  )
  const assignBarNode = assignBarOn && active && draft ? (
    <TriageAssignBar
      key={`assign-${active.id}`}
      disabled={isCommitting}
      divers={assignmentPills}
      likelyId={likelyDiver?.id ?? null}
      selectedIds={assignedIds}
      maxSelected={draft.assignment_mode === 'synchro' ? 2 : MAX_ASSIGNED_DIVERS}
      onDiver={handleDiverChipClick}
      sessionId={sessionFilter}
      canCreate={canCreateDiver}
      mode={draft.assignment_mode}
      onMode={setAssignmentMode}
      confirm={!expressMode || draft.assignment_mode !== 'solo' ? {
        label: t('clipTriage.journey.assign'),
        disabled: keepDisabled,
        onConfirm: () => void commitKeep(),
      } : null}
      onSkip={() => void commitSkip()}
      onReject={() => void commitReject()}
      hideReject={selfTriage}
      hideModes={singleOwnDiver}
      hideSearch={singleOwnDiver}
      skipLabel={selfTriage ? t('clipTriage.selfTriage.notMine') : undefined}
      primaryLabel={singleOwnDiver ? t('clipTriage.selfTriage.mineShort') : undefined}
    />
  ) : null
  // Correcting the diver in details stays in the bar: no form, no keyboard.
  const diverSearchNode = journeyOn && active && draft && diverEditTarget ? (
    <TriageDiverSearch
      key={`edit-${active.id}:${diverEditTarget}`}
      disabled={isCommitting}
      ranked={quickDivers}
      selectedIds={[diverEditTarget === 'primary' ? draft.diver_id : partnerId].filter((id): id is number => id != null)}
      excludeId={diverEditTarget === 'primary' ? partnerId : draft.diver_id}
      sessionId={active.session_id}
      canCreate={false}
      showRecent
      targets={partnerId != null ? (['primary', 'partner'] as const).map((target) => ({
        label: (target === 'primary' ? primaryName : partnerName) ?? '',
        active: diverEditTarget === target,
        onSelect: () => setDiverEdit({ clipId: active.id, target }),
      })) : undefined}
      onPick={(diver) => {
        rememberDiver(diver)
        updateDraft(diverEditTarget === 'primary' ? { diver_id: diver.id } : { other_diver_ids: [diver.id] })
        closeDiverEdit()
      }}
      onClose={closeDiverEdit}
    />
  ) : null
  const stepBarNode = diverSearchNode ?? journeyNode ?? assignBarNode
  const journeyShown = Boolean(stepBarNode && (diverSearchNode || !diverEditTarget) && !showDiverFilter)
  // The step bar shows time within the clip: session time says nothing here.
  const clipClock = (() => {
    if (!draft) return ''
    const start = loop?.start ?? draft.trimmed_start_s
    const length = Math.max(0, (loop?.end ?? draft.trimmed_end_s) - start)
    const elapsed = Math.min(length, Math.max(0, currentTime - start))
    const tenths = new Intl.NumberFormat(i18n.language, { minimumFractionDigits: 1, maximumFractionDigits: 1 })
    return `${tenths.format(elapsed)} / ${Math.round(length)} s`
  })()

  const dockCols = (editingRecent || !selfTriage) && tab === 'pending' ? 3 : 2
  const editorActions = (mobile: boolean) => (
    <div className={mobile ? 'triage-mobile-actions' : 'triage-dock'} data-cols={!mobile ? dockCols : undefined}>
      {editingRecent ? (
        <button type="button" className={mobile ? 'triage-mobile-btn-skip' : 'triage-ctrl-btn px-3'} disabled={isCommitting} onClick={closeRecentEdit}>
          {t('common.cancel')}
        </button>
      ) : selfTriage && tab === 'incomplete' ? (
        <button
          type="button"
          className={mobile ? 'triage-mobile-btn-skip' : 'triage-btn-skip'}
          disabled={isCommitting}
          onClick={() => void commitReturnToSkipped()}
        >
          {mobile && <SkipForward size={18} aria-hidden />}
          {t('clipTriage.selfTriage.notMine')}
        </button>
      ) : !selfTriage ? <button
        type="button"
        className={mobile ? 'triage-mobile-btn-reject' : 'triage-btn-reject'}
        disabled={isCommitting}
        onClick={() => void commitReject()}
      >
        {mobile && <X size={18} aria-hidden />}
        {t('clipTriage.reject')}
      </button> : null}
      {tab === 'pending' && (
        <button
          type="button"
          className={mobile ? 'triage-mobile-btn-skip' : 'triage-btn-skip'}
          onClick={() => void commitSkip()}
        >
          {mobile && <SkipForward size={18} aria-hidden />}
          {selfTriage ? t('clipTriage.selfTriage.notMine') : t('clipTriage.skip')}
        </button>
      )}
      {mobile && editingDetails && !journeyOn && (
        <button
          type="button"
          className="triage-mobile-btn-note"
          aria-label={t('clipTriage.notePlaceholder')}
          onClick={() => {
            noteInputRef.current?.scrollIntoView?.({ block: 'nearest' })
            noteInputRef.current?.focus({ preventScroll: true })
          }}
        >
          <MessageSquare size={18} aria-hidden />
        </button>
      )}
      <button
        type="button"
        className={mobile ? 'triage-mobile-btn-keep' : 'triage-btn-keep'}
        disabled={keepDisabled}
        onClick={() => void commitKeep(canSubmitSingleMine && draft?.diver_id == null ? divers[0] : undefined)}
      >
        {mobile && <Check size={18} aria-hidden />}
        {keepButtonLabel}
      </button>
    </div>
  )
  const sessionControls = selfTriage ? null : (
    <>
          {sessionsList.length > 0 && (
            <select
              aria-label={t('clipTriage.filterSession')}
              className="app-input min-h-[38px] py-1 text-xs"
              value={sessionFilter ?? ''}
              onChange={(e) => setSessionId(e.target.value)}
            >
              <option value="">{t('clipTriage.allSessions')}</option>
              {sessionsList.map((s) => (
                <option key={s.session_id} value={s.session_id}>
                  {s.title || s.date} ({s.pending})
                </option>
              ))}
            </select>
          )}
          {sessionsList.length > 0 && sessionsHasMore && (
            <button
              type="button"
              className="app-input min-h-[38px] py-1 text-xs"
              disabled={loadingMoreSessions}
              aria-label={t('clipTriage.loadMoreSessions')}
              onClick={() => void loadMoreSessions()}
            >
              + {t('clipTriage.loadMore')}
            </button>
          )}
    </>
  )

  const backButton = (mobile: boolean) => {
    const className = mobile ? 'triage-mobile-icon-btn' : 'triage-ctrl-btn'
    return editingRecent ? (
      <button type="button" className={className} onClick={closeRecentEdit} disabled={isCommitting} aria-label={t('clipTriage.tabRecent')}>
        <ArrowLeft size={18} aria-hidden />
      </button>
    ) : (
      <Link to={backTarget} className={className} aria-label={backLabel}>
        <ArrowLeft size={18} aria-hidden />
      </Link>
    )
  }

  const videoPlayers = active && [
    { key: activeMediaKey, url: activeMediaUrl, poster: active.video_poster_url, start: null },
    ...standbys,
  ].map(({ key, url, poster, start }) => {
    const warmup = start !== null
    return (
      <video
        key={key}
        ref={warmup ? undefined : videoRef}
        src={url}
        poster={poster}
        aria-hidden={warmup || undefined}
        className={[
          showMobileFullscreen && 'triage-mobile-video',
          warmup && 'triage-video-standby',
        ].filter(Boolean).join(' ') || undefined}
        playsInline
        muted={warmup || muted}
        preload="auto"
        onLoadStart={warmup ? undefined : ({ currentTarget }) => {
          if (currentTarget === videoRef.current) setPlaying(false)
        }}
        onPlay={warmup ? undefined : ({ currentTarget }) => {
          if (currentTarget === videoRef.current && clipStatsRef.current.id === activeCandidateId) {
            clipStatsRef.current.plays += 1
          }
        }}
        onPlaying={warmup ? undefined : ({ currentTarget }) => {
          if (currentTarget !== videoRef.current || activePlayback.current !== playbackIdentity) return
          if (sourceKey?.startsWith('preview:')) setStartedRemote(activeMediaKey)
          setPlaying(true)
          setBuffering(false)
          setHalted(null)
          const stats = clipStatsRef.current
          if (stats.id === activeCandidateId && !stats.ready) {
            stats.ready = true
            logTriage('clip_ready', {
              local: Boolean(source?.local), ready_ahead: readyAhead,
              source: source?.local ? 'local' : sourceKey?.startsWith('preview:') ? 'preview' : 'original',
            })
          }
        }}
        onPause={warmup ? undefined : ({ currentTarget }) => {
          if (currentTarget === videoRef.current) setPlaying(false)
        }}
        onError={warmup ? undefined : (event) => recoverVideo(event.currentTarget, 'media_error')}
        onClick={warmup ? undefined : togglePlayPause}
        onLoadedMetadata={warmup ? ({ currentTarget }) => {
          if (Math.abs(currentTarget.currentTime - start) > 0.01) currentTarget.currentTime = start
        } : onVideoMetadata}
      />
    )
  })

  const showsPause = !halted && Boolean(source) && !unplayable
  const mediaOverlay = mediaWait ? (
    <div className="triage-media-wait" role="status" aria-live="polite" data-kind={mediaWait.kind}>
      {mediaWait.kind === 'original' ? (
        <>
          <p>{t(mediaWait.missing ? 'clipTriage.previewMissing' : 'clipTriage.previewPending')}</p>
          <button type="button" className="touch-target rounded-lg border border-app-accent px-4 text-xs font-semibold text-app-accent" onClick={() => active && setOriginalOptIn(active.id)}>
            {t('clipTriage.playOriginal')}
          </button>
        </>
      ) : (
        <>
          <svg className="triage-media-ring" viewBox="0 0 36 36" aria-hidden data-indeterminate={mediaWait.percent == null || mediaWait.kind === 'offline'}>
            <circle cx="18" cy="18" r="15.5" pathLength="100" className="triage-media-ring-track" />
            <circle cx="18" cy="18" r="15.5" pathLength="100" className="triage-media-ring-value" strokeDasharray={`${mediaWait.percent ?? 25} 100`} />
          </svg>
          <p>
            {mediaWait.kind === 'offline'
              ? t('clipTriage.mediaOffline')
              : mediaWait.percent == null ? t('clipTriage.mediaLoading') : t('clipTriage.mediaLoadingPercent', { percent: mediaWait.percent })}
          </p>
        </>
      )}
    </div>
  ) : source && !source.local && buffering && !halted && !unplayable ? (
    <div className="triage-media-wait" role="status" data-kind="buffering">
      <svg className="triage-media-ring" viewBox="0 0 36 36" aria-hidden data-indeterminate="true">
        <circle cx="18" cy="18" r="15.5" pathLength="100" className="triage-media-ring-track" />
        <circle cx="18" cy="18" r="15.5" pathLength="100" className="triage-media-ring-value" strokeDasharray="25 100" />
      </svg>
    </div>
  ) : null

  const platformAnnouncement = (
    <span className="sr-only" aria-live="polite">{platformPrefix ? t('clipTriage.kbdPlatformPick') : ''}</span>
  )

  /** One phone tab bar for the clip stage and the list page, so switching tabs never changes its shape. */
  const displayedPendingCount = selfTriage
    ? Math.max(0, (summary?.pending_count ?? 0) - passedCount)
    : (summary?.pending_count ?? 0)
  const mobileTabs = (
    <div className="triage-mobile-tabs" role="tablist" aria-label={t('clipTriage.tabsAria')}>
      <button type="button" role="tab" className="triage-mobile-tab" aria-label={selfTriage ? t('clipTriage.selfTriage.tabPending') : t('clipTriage.tabPending')} aria-selected={tab === 'pending'} onClick={() => setTab('pending')}>
        <span>{selfTriage ? t('clipTriage.selfTriage.tabPendingShort') : t('clipTriage.tabPendingShort')}</span>
        <span className="tabular-nums text-app-accent">{displayedPendingCount}</span>
      </button>
      <button type="button" role="tab" className="triage-mobile-tab" aria-label={t('clipTriage.tabIncomplete')} aria-selected={tab === 'incomplete'} onClick={() => setTab('incomplete')}>
        <span>{t('clipTriage.tabIncompleteShort')}</span>
        <span className="tabular-nums text-amber-300">{summary?.incomplete_count ?? 0}</span>
      </button>
      <button type="button" role="tab" className="triage-mobile-tab" aria-selected={tab === 'recent'} onClick={() => setTab('recent')}>
        <span>{selfTriage ? t('clipTriage.selfTriage.tabRecent') : t('clipTriage.tabRecent')}</span>
      </button>
    </div>
  )

  if (showMobileFullscreen && active && draft) {
    return (
      <div
        className="triage-mobile-stage"
        data-clip-id={active.id}
        style={keyboardOpen ? { height: mobileViewport.height } : undefined}
        data-keyboard-open={keyboardOpen}
        data-expanded={expandedPlayer}
        data-panel-open={reviewPanelOpen}
        data-flash={flash?.tone}
        data-journey={journeyShown ? journeyLayout : undefined}
        data-simple-self={tab === 'pending' && singleOwnDiver ? 'true' : undefined}
      >
        <MobileShellActions />
        {platformAnnouncement}

        <div className="triage-mobile-player">
          <div className="triage-mobile-top">
            <header className="triage-mobile-topbar">
              {backButton(true)}

              {mobileTabs}

              {tab === 'pending' && !singleOwnDiver ? (
                <button
                  type="button"
                  className="triage-mobile-icon-btn"
                  aria-label={t('clipTriage.expressMode')}
                  aria-pressed={expressMode}
                  onClick={() => setExpressMode((v) => !v)}
                  title={t('clipTriage.expressHint')}
                >
                  <Zap size={18} aria-hidden />
                </button>
              ) : tab === 'incomplete' && !singleOwnDiver ? (
                <button
                  type="button"
                  className="triage-mobile-icon-btn"
                  aria-label={t('clipTriage.searchDiver')}
                  onClick={() => {
                    setShowDiverFilter(true)
                    reviewControlsRef.current?.scrollIntoView?.({ block: 'start' })
                  }}
                >
                  <ListFilter size={18} aria-hidden />
                </button>
              ) : <span className="w-[42px] shrink-0" aria-hidden="true" />}
            </header>
            {reviewProgress}
            {syncChip}
          </div>

          <div
            ref={setVisualEl}
            className="triage-mobile-visual"
            data-zoomed={zoom.scale > 1 || undefined}
            style={{ '--zoom-s': zoom.scale, '--zoom-x': `${zoom.x}px`, '--zoom-y': `${zoom.y}px` } as React.CSSProperties}
          >
            {videoPlayers}
            {zoom.scale > 1 && (
              <button type="button" className="triage-zoom-reset" onClick={resetZoom} aria-label={t('clipTriage.journey.zoomReset')}>
                {zoom.scale.toFixed(1)}× <RotateCcw size={13} aria-hidden />
              </button>
            )}

            {halted && source && !unplayable && (
              <button
                type="button"
                className="triage-mobile-play-indicator"
                aria-label={t('clipTriage.play')}
                onClick={togglePlayPause}
              >
                <Play size={34} fill="currentColor" aria-hidden />
              </button>
            )}
            {mediaOverlay}

            {error && (
              <p role="alert" className="triage-mobile-error">
                {error}
              </p>
            )}

            {unplayable && (
              <div className="triage-unplayable" role="alert">
                <p>{t('clipTriage.unplayable')}</p>
                <button type="button" className="touch-target rounded-lg bg-app-accent px-4 text-xs font-semibold text-black" onClick={retryVideo}>
                  {t('sessionVideo.retry')}
                </button>
                <a
                  href={active.video_download_url}
                  className="touch-target inline-flex items-center gap-2 rounded-lg border border-app-accent px-4 text-xs font-semibold text-app-accent"
                >
                  <Download size={14} aria-hidden />
                  {t('clipTriage.downloadOriginal')}
                </a>
              </div>
            )}

            {flash && (
              <div className="triage-flash-badge" data-tone={flash.tone}>
                <span>{flash.label}</span>
              </div>
            )}
          </div>

          <div className="triage-mobile-transport">
            {undoEntry && !selfTriage ? (
              <div className="triage-mobile-undo" role="status">
                <span className="sr-only">{undoEntry.label}</span>
                <button type="button" onClick={() => void handleUndo()}>
                  <Undo2 size={14} aria-hidden />
                  {t('clipTriage.undo')}
                </button>
              </div>
            ) : null}
            {diverNameButton ? (
              <div className="triage-mobile-clip-label">{diverNameButton}</div>
            ) : !(selfTriage && undoEntry) && !undoEntry && !(journeyShown && !editingDetails) ? (
              <span className="triage-mobile-clip-label" title={selfTriage ? undefined : active.video_filename}>
                {editingDetails
                  ? (singleOwnDiver ? '' : assignedNames || t('clipTriage.unassigned'))
                  : selfTriage
                    ? `${active.session_title || active.session_date || ''}`
                    : active.video_filename}
                {saveState === 'saving' ? ` · ${t('clipTriage.saving')}` : ''}
                {saveState === 'error' ? ` · ${t('clipTriage.saveErrorShort')}` : ''}
              </span>
            ) : selfTriage && !editingDetails ? (
              <span className="triage-mobile-clip-label">
                {`${formatClipTime(active.effective_start_s)}–${formatClipTime(active.effective_end_s)}`}
              </span>
            ) : null}

            <input
              type="range"
              className="triage-seg-range triage-mobile-scrubber"
              aria-label={t('clipTriage.scrubAria')}
              min={loop?.start ?? draft.trimmed_start_s}
              max={Math.max((loop?.start ?? draft.trimmed_start_s) + 0.5, loop?.end ?? draft.trimmed_end_s)}
              step={0.05}
              value={Math.max(loop?.start ?? draft.trimmed_start_s, Math.min(loop?.end ?? draft.trimmed_end_s, currentTime))}
              onChange={(e) => {
                const target = Number(e.target.value)
                if (videoRef.current) videoRef.current.currentTime = Math.max(0, target - offsetRef.current)
                setCurrentTime(target)
              }}
            />
            <span className="triage-mobile-timecode">
              {journeyShown ? clipClock : `${formatClipTime(currentTime)} / ${formatClipTime(loop?.end ?? draft.trimmed_end_s)}`}
            </span>
          </div>

          <div className="triage-mobile-rail">
            <button
              type="button"
              className="triage-mobile-rail-btn"
              aria-label={muted ? t('clipTriage.unmute') : t('clipTriage.mute')}
              aria-pressed={!muted}
              onClick={toggleSound}
            >
              {muted ? <VolumeX size={20} aria-hidden /> : <Volume2 size={20} aria-hidden />}
            </button>

            <button
              type="button"
              className="triage-mobile-rail-btn"
              aria-label={t('clipTriage.speed')}
              aria-pressed={speedIdx !== 0}
              onClick={() => setSpeedIdx((i) => (i + 1) % SPEEDS.length)}
            >
              <span className="font-mono text-sm font-bold">{SPEEDS[speedIdx]}×</span>
            </button>

            {!expandedPlayer && !editingPublished && !(selfTriage && tab === 'pending') && (
              <button
                type="button"
                className="triage-mobile-rail-btn"
                aria-label={t('clipTriage.trim')}
                aria-pressed={trimOpen || isTrimmed}
                onClick={() => {
                  if (mobileDockRef.current) mobileDockRef.current.scrollTop = 0
                  setTrimOpen((v) => !v)
                }}
              >
                <Scissors size={20} aria-hidden />
              </button>
            )}
            {!expandedPlayer && tab === 'pending' && !selfTriage && (
              <button
                type="button"
                className="triage-mobile-rail-btn"
                aria-label={t('clipTriage.reviewPanel')}
                aria-expanded={reviewPanelOpen}
                onClick={() => setReviewPanelOpen((value) => !value)}
              >
                <SlidersHorizontal size={18} aria-hidden />
              </button>
            )}
            <button
              type="button"
              className="triage-mobile-rail-btn"
              aria-label={expandLabel}
              title={expandLabel}
              onClick={() => setExpandedPlayer((value) => !value)}
            >
              {expandIcon}
            </button>
          </div>
        </div>

        {/* The form scrolls independently of playback. */}
        <div ref={mobileDockRef} className="triage-mobile-dock" data-diver-edit={Boolean(diverEditTarget && !diverSearchNode)}>
          {trimOpen && !diverEditTarget && (
            <div className="triage-mobile-trim">
              <div className="triage-mobile-trim-side">
                <span>{t('clipTriage.start')}</span>
                <button type="button" aria-label={t('clipTriage.nudgeStartEarlier')} onClick={() => nudgeBound('start', -1)}>-1s</button>
                <button type="button" aria-label={t('clipTriage.nudgeStartLater')} onClick={() => nudgeBound('start', 1)}>+1s</button>
              </div>
              <span className="font-mono text-[11px] font-semibold text-white/90">
                {Math.round(draft.trimmed_end_s - draft.trimmed_start_s)}s
              </span>
              <div className="triage-mobile-trim-side">
                <span>{t('clipTriage.end')}</span>
                <button type="button" aria-label={t('clipTriage.nudgeEndEarlier')} onClick={() => nudgeBound('end', -1)}>-1s</button>
                <button type="button" aria-label={t('clipTriage.nudgeEndLater')} onClick={() => nudgeBound('end', 1)}>+1s</button>
              </div>
            </div>
          )}

          {!assignBarNode && assignmentNode}
          {journeyShown ? stepBarNode : journeyNode && showDiverFilter ? (
            <div className="triage-mobile-details">
              {reviewControls}
              <div className="triage-journey-switches">
                <button type="button" className="triage-journey-switch" onClick={() => setStepBarLayout(journeyLayout === 'overlay' ? 'docked' : 'overlay')}>
                  {t(journeyLayout === 'overlay' ? 'clipTriage.journey.docked' : 'clipTriage.journey.overlay')}
                </button>
                <button type="button" className="triage-journey-switch" onClick={() => setJourneyLayout(false)}>
                  {t('clipTriage.journey.classic')}
                </button>
              </div>
            </div>
          ) : editingDetails && (
            <div className="triage-mobile-details">
              {tab === 'incomplete' && !editingRecent && !journeyOn && !diverEditTarget && (
                <button type="button" className="triage-journey-switch" onClick={() => setJourneyLayout(true)}>
                  {t('clipTriage.journey.tryCards')}
                </button>
              )}
              {metadataFieldsNode}
              {!diverEditTarget && reviewControls}
            </div>
          )}
          {tab === 'pending' && sessionsList.length > 0 && (
            <div className="triage-mobile-session triage-panel-only">{sessionControls}</div>
          )}
        </div>
        {!journeyShown && <div className="triage-mobile-footer">{editorActions(true)}</div>}
        {selfTriage && undoEntry && (
          <div className="triage-undo-toast" role="status">
            <span>{undoEntry.label}</span>
            <button type="button" onClick={() => void handleUndo()} className="inline-flex items-center gap-1.5">
              <Undo2 size={14} aria-hidden />
              {t('clipTriage.undo')}
            </button>
          </div>
        )}

      </div>
    )
  }

  return (
    <div
      className={showEditor || selfTriage ? 'triage-page triage-desktop-stage' : 'triage-page'}
      data-panel-open={reviewPanelOpen}
      data-simple-self={showEditor && tab === 'pending' && singleOwnDiver ? 'true' : undefined}
      data-self-list={isMobile && selfTriage && !showEditor ? 'true' : undefined}
    >
      <MobileShellActions />
      {platformAnnouncement}

      {syncChip}

      {isMobile && selfTriage ? (
        <header className="triage-mobile-topbar">
          {backButton(true)}
          {mobileTabs}
          <span className="w-[42px] shrink-0" aria-hidden="true" />
        </header>
      ) : (
        <header className="triage-topbar">
          {(showEditor || editingRecent || selfTriage) && backButton(false)}
          {isMobile ? mobileTabs : (
            <div className="triage-tabs" role="tablist" aria-label={t('clipTriage.tabsAria')}>
              <button type="button" role="tab" className="triage-tab" aria-selected={tab === 'pending'} onClick={() => setTab('pending')}>
                <span className="triage-tab-inner">
                  {selfTriage ? t('clipTriage.selfTriage.tabPending') : t('clipTriage.tabPending')}
                  <span className="triage-tab-count text-app-accent">{displayedPendingCount}</span>
                </span>
              </button>
              <button type="button" role="tab" className="triage-tab" aria-selected={tab === 'incomplete'} onClick={() => setTab('incomplete')}>
                <span className="triage-tab-inner">
                  {t('clipTriage.tabIncomplete')}
                  <span className="triage-tab-count text-amber-300">{summary?.incomplete_count ?? 0}</span>
                </span>
              </button>
              <button type="button" role="tab" className="triage-tab" aria-selected={tab === 'recent'} onClick={() => setTab('recent')}>
                <span className="triage-tab-inner">
                  {selfTriage ? t('clipTriage.selfTriage.tabRecent') : t('clipTriage.tabRecent')}
                </span>
              </button>
            </div>
          )}

          <div className="triage-top-controls">
            {/* First so its reserved width sits left of the controls: the row keeps
                a flush right edge and the express toggle never shifts on save. */}
            <span className="triage-save-cue" data-state={saveState} role="status">
              {saveState === 'saving' && t('clipTriage.saving')}
              {saveState === 'saved' && <><Check size={13} aria-hidden /> {t('clipTriage.saved')}</>}
              {saveState === 'error' && t('clipTriage.saveErrorShort')}
            </span>
            {tab === 'pending' && !singleOwnDiver && (
              <button
                type="button"
                className="triage-express-toggle"
                aria-pressed={expressMode}
                onClick={() => setExpressMode((v) => !v)}
                title={t('clipTriage.expressHint')}
              >
                <Zap size={14} aria-hidden />
                <span>{t('clipTriage.expressMode')}</span>
              </button>
            )}
            {showEditor && tab === 'pending' && !selfTriage && (
              <button
                type="button"
                className="triage-express-toggle"
                aria-expanded={reviewPanelOpen}
                onClick={() => setReviewPanelOpen((value) => !value)}
              >
                <SlidersHorizontal size={15} aria-hidden />
                {t('clipTriage.reviewPanel')}
              </button>
            )}
            {sessionControls}
          </div>
        </header>
      )}

      {reviewProgress}

      {!showEditor && !loading && (!queueEmpty || diverFilter != null) && reviewControls}

      {error && <p role="alert" className="border-l-2 border-red-400 bg-app-panel px-3 py-2 text-sm text-red-300">{error}</p>}

      {undoEntry && (
        <div className="triage-undo-toast" role="status">
          <span>{undoEntry.label}</span>
          <button type="button" onClick={() => void handleUndo()} className="inline-flex items-center gap-1.5">
            <Undo2 size={14} aria-hidden />
            {t('clipTriage.undo')}
          </button>
        </div>
      )}

      {showEditor && active && draft ? (
        <div className="triage-workspace">
          {/* LEFT: Looping B2 Segment Stage */}
          <section className="triage-stage-col">
            <div className="triage-video-shell" data-flash={flash?.tone} data-expanded={expandedPlayer}>
              <div className="triage-hud-top">
                <span className="triage-hud-pill">
                  <span className="triage-hud-dot" />
                  {selfTriage
                    ? `${active.session_title || active.session_date} · ${formatClipTime(active.effective_start_s)}–${formatClipTime(active.effective_end_s)}`
                    : `${active.session_title || active.session_date} · ${active.video_filename}`}
                </span>
                {!selfTriage && active.confidence != null && (
                  <span className="triage-hud-pill font-mono">
                    {Math.round(active.confidence * 100)}%
                  </span>
                )}
              </div>

              <div className="triage-desktop-visual">
                {videoPlayers}
                {mediaOverlay}
                {unplayable && (
                  <div className="triage-unplayable" role="alert">
                    <p>{t('clipTriage.unplayable')}</p>
                    <button type="button" className="touch-target rounded-lg bg-app-accent px-4 text-xs font-semibold text-black" onClick={retryVideo}>
                      {t('sessionVideo.retry')}
                    </button>
                    <a
                      href={active.video_download_url}
                      className="touch-target inline-flex items-center gap-2 rounded-lg border border-app-accent px-4 text-xs font-semibold text-app-accent"
                    >
                      <Download size={14} aria-hidden />
                      {t('clipTriage.downloadOriginal')}
                    </a>
                  </div>
                )}

                {flash && (
                  <div className="triage-flash-badge" data-tone={flash.tone}>
                    <span>{flash.label}</span>
                  </div>
                )}
              </div>

              <div className="triage-hud-bottom">
                <input
                  type="range"
                  className="triage-seg-range"
                  aria-label={t('clipTriage.scrubAria')}
                  min={loop?.start ?? draft.trimmed_start_s}
                  max={Math.max((loop?.start ?? draft.trimmed_start_s) + 0.5, loop?.end ?? draft.trimmed_end_s)}
                  step={0.1}
                  value={Math.max(loop?.start ?? draft.trimmed_start_s, Math.min(loop?.end ?? draft.trimmed_end_s, currentTime))}
                  onChange={(e) => {
                    const target = Number(e.target.value)
                    if (videoRef.current) videoRef.current.currentTime = Math.max(0, target - offsetRef.current)
                    setCurrentTime(target)
                  }}
                />
                <div className="triage-transport">
                  <div className="triage-transport-left">
                    <button
                      type="button"
                      className="triage-ctrl-btn"
                      // Nothing to play until the clip has downloaded (or may be streamed).
                      disabled={!source}
                      onClick={togglePlayPause}
                    >
                      {showsPause ? <Pause size={13} aria-hidden /> : <Play size={13} aria-hidden />}
                      <span>{showsPause ? t('clipTriage.pause') : t('clipTriage.play')}</span>
                    </button>
                    <button
                      type="button"
                      className="triage-ctrl-btn"
                      aria-label={muted ? t('clipTriage.unmute') : t('clipTriage.mute')}
                      aria-pressed={!muted}
                      onClick={toggleSound}
                    >
                      {muted ? <VolumeX size={14} aria-hidden /> : <Volume2 size={14} aria-hidden />}
                    </button>
                    <button
                      type="button"
                      className="triage-ctrl-btn font-mono"
                      onClick={() => setSpeedIdx((i) => (i + 1) % SPEEDS.length)}
                    >
                      {SPEEDS[speedIdx]}×
                    </button>
                    {!editingPublished && !expandedPlayer && !(selfTriage && tab === 'pending') && (
                      <button
                        type="button"
                        className="triage-ctrl-btn"
                        aria-label={t('clipTriage.trim')}
                        aria-expanded={trimOpen}
                        onClick={() => setTrimOpen((value) => !value)}
                      >
                        <Scissors size={15} aria-hidden />
                      </button>
                    )}
                    <button
                      type="button"
                      className="triage-ctrl-btn"
                      aria-label={expandLabel}
                      title={expandLabel}
                      onClick={() => setExpandedPlayer((value) => !value)}
                    >
                      {expandIcon}
                    </button>
                  </div>
                  <span className="triage-hud-pill font-mono">
                    {formatClipTime(currentTime)} / {formatClipTime(loop?.end ?? draft.trimmed_end_s)}
                  </span>
                </div>
              </div>
            </div>

            {trimOpen && (
              <div className="triage-trim-strip">
                <div className="triage-trim-group">
                  <span>{t('clipTriage.start')}</span>
                  <button type="button" className="triage-nudge" aria-label={t('clipTriage.nudgeStartEarlier')} onClick={() => nudgeBound('start', -1)}>-1s</button>
                  <button type="button" className="triage-nudge" aria-label={t('clipTriage.nudgeStartLater')} onClick={() => nudgeBound('start', 1)}>+1s</button>
                </div>
                <span className="triage-trim-window">
                  {formatClipTime(draft.trimmed_start_s)}–{formatClipTime(draft.trimmed_end_s)} · {Math.round(draft.trimmed_end_s - draft.trimmed_start_s)}s
                </span>
                <div className="triage-trim-group">
                  <span>{t('clipTriage.end')}</span>
                  <button type="button" className="triage-nudge" aria-label={t('clipTriage.nudgeEndEarlier')} onClick={() => nudgeBound('end', -1)}>-1s</button>
                  <button type="button" className="triage-nudge" aria-label={t('clipTriage.nudgeEndLater')} onClick={() => nudgeBound('end', 1)}>+1s</button>
                </div>
              </div>
            )}

            <div className="triage-kbd-bar">
              {tab === 'pending' && singleOwnDiver ? (
                <>
                  <span><span className="triage-kbd">{t('clipTriage.kbdEnter')}</span>{t('clipTriage.selfTriage.mineShort')}</span>
                  <span><span className="triage-kbd">→</span>{t('clipTriage.selfTriage.notMine')}</span>
                </>
              ) : tab === 'pending' ? (
                <>
                  <span><span className="triage-kbd">A–Z</span>{t('clipTriage.kbdTypeName')}</span>
                  <span><span className="triage-kbd">1–6</span>{t('clipTriage.kbdDiver')}</span>
                  <span>
                    <span className="triage-kbd">{t('clipTriage.kbdEnter')}</span>
                    {typed ? t('clipTriage.kbdAssign') : likelyDiver ? likelyDiver.display_name : keepButtonLabel}
                  </span>
                  {typed
                    ? <span><span className="triage-kbd">Esc</span>{t('clipTriage.kbdClear')}</span>
                    : <span><span className="triage-kbd">→</span>{selfTriage ? t('clipTriage.selfTriage.notMine') : t('clipTriage.skip')}</span>}
                </>
              ) : detailStep === 'apparatus' ? (
                platformPrefix ? (
                  <>
                    <span>
                      <span className="triage-kbd triage-kbd-active">P</span>
                      <span className="triage-kbd">1 3 5 7 0</span>
                      {t('clipTriage.kbdPlatformPick')}
                    </span>
                    <span><span className="triage-kbd">Esc</span>{t('common.cancel')}</span>
                  </>
                ) : (
                  <>
                    <span><span className="triage-kbd">1 3</span>{t('clipTriage.springboard')}</span>
                    <span><span className="triage-kbd">5 7 0</span>{t('clipTriage.platform')}</span>
                    <span><span className="triage-kbd">P 1/3</span>{t('clipTriage.kbdPlatformLow')}</span>
                    {suggestedApparatus && (
                      <span>
                        <span className="triage-kbd">{t('clipTriage.kbdEnter')}</span>
                        {t(`clipTriage.${suggestedApparatus.platform_type}`)} {suggestedApparatus.height}
                      </span>
                    )}
                  </>
                )
              ) : detailStep === 'rating' ? (
                <span>
                  <span className="triage-kbd">F B M G P</span>
                  {isSynchro
                    ? t('clipTriage.synchroRatingFor', { name: ratingSlot === 1 ? primaryDiverName : partnerDiverName })
                    : t('diveManagement.rating')}
                </span>
              ) : detailStep === 'code' ? (
                <>
                  <span><span className="triage-kbd">0–9 A–D</span>{t('deposits.code')}</span>
                  {suggestedCode && <span><span className="triage-kbd">{t('clipTriage.kbdEnter')}</span>{suggestedCode}</span>}
                </>
              ) : (
                <>
                  {!draft.secondRating && (
                    <span><span className="triage-kbd">F B M G P</span>{t('clipTriage.secondRating')}</span>
                  )}
                  <span><span className="triage-kbd">{t('clipTriage.kbdEnter')}</span>{keepButtonLabel}</span>
                </>
              )}
              {detailStep && detailStep !== 'code' && <span><span className="triage-kbd">⌫</span>{t('clipTriage.kbdBack')}</span>}
              {detailStep && <span><span className="triage-kbd">N</span>{t('deposits.note')}</span>}
              <span><span className="triage-kbd">{t('clipTriage.kbdSpace')}</span>{t('clipTriage.kbdPlay')}</span>
              <span><span className="triage-kbd">⇧</span>{t('clipTriage.kbdWholeClip')}</span>
              {!editingRecent && !selfTriage && <span><span className="triage-kbd">{COMMAND_KEY}⌫</span>{t('clipTriage.reject')}</span>}
              {!editingRecent && <span><span className="triage-kbd">{COMMAND_KEY}Z</span>{t('clipTriage.undo')}</span>}
            </div>
          </section>

          <aside className="triage-panel">
            {tab === 'pending' && singleOwnDiver && (
              <>
                <p className="triage-self-prompt">{t('clipTriage.selfTriage.prompt')}</p>
                <p className="triage-self-hint">{t('clipTriage.selfTriage.hint')}</p>
              </>
            )}
            {assignmentNode}
            {editingDetails && (
              <>
                {metadataFieldsNode}
                {!diverEditTarget && reviewControls}
              </>
            )}
            {editorActions(false)}
          </aside>
        </div>
      ) : queueEmpty ? (
        <div className="app-panel triage-queue-empty" role="status">
          <Check size={22} aria-hidden className="text-app-accent" />
          <p>
            {selfTriage && tab === 'pending' && passedCount > 0
              ? t('clipTriage.selfTriage.doneTitle')
              : t(diverFilter != null ? 'clipTriage.emptyList' : tab === 'pending' ? 'clipTriage.pendingEmpty' : 'clipTriage.incompleteEmpty')}
          </p>
          <div className="flex flex-wrap items-center justify-center gap-2">
            {selfTriage && tab === 'pending' && passedCount > 0 && (
              <button
                type="button"
                className="touch-target inline-flex items-center justify-center gap-2 rounded-lg border border-app px-4 text-sm font-semibold text-app-text"
                onClick={() => {
                  passedIdsRef.current.clear()
                  setPassedCount(0)
                  setTriagedByTab((prev) => ({ ...prev, pending: 0 }))
                  void loadQueue()
                }}
              >
                <RotateCcw size={15} aria-hidden />
                {t('clipTriage.selfTriage.reviewAgain')}
              </button>
            )}
            {selfTriage && tab === 'pending' && (summary?.incomplete_count ?? 0) > 0 && (
              <button
                type="button"
                className="touch-target inline-flex items-center justify-center gap-2 rounded-lg bg-app-accent px-4 text-sm font-bold text-black"
                onClick={() => void setTab('incomplete')}
              >
                {t('clipTriage.selfTriage.complete', { count: summary?.incomplete_count ?? 0 })}
              </button>
            )}
            <Link to={backTarget} className="touch-target inline-flex items-center justify-center gap-2 rounded-lg border border-app-accent px-4 text-sm font-semibold text-app-accent">
              {selfTriage ? t('clipTriage.selfTriage.backToSession') : t('clipTriage.finishReview')}
            </Link>
          </div>
        </div>
      ) : loading || loadingMore || (tab !== 'recent' && !error) ? (
        <PageLoading />
      ) : tab !== 'recent' ? (
        <div className="app-panel py-10 text-center">
          <button
            type="button"
            className="touch-target border border-app-accent px-4 text-sm font-semibold text-app-accent"
            onClick={() => {
              setError('')
              void (hasMore ? loadMoreItems() : loadQueue())
            }}
          >
            {t('sessionVideo.retry')}
          </button>
        </div>
      ) : (
        <div className="triage-queue-list">
          {!editingRecent && !error && !selfTriage && (
            <Link to={backTarget} className="touch-target inline-flex items-center justify-center gap-2 self-end rounded-lg bg-app-accent px-4 text-sm font-bold text-black">
              <Check size={17} aria-hidden />
              {t('clipTriage.finishReview')}
            </Link>
          )}
          {items.length === 0 && !hasMore ? (
            <div className="app-panel py-10 text-center text-sm text-app-muted">
              {t('clipTriage.emptyList')}
            </div>
          ) : (
            <>
              {items.map((item) => (
                <article key={item.id} className="triage-queue-row">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-app-text">
                        {item.dive_code ? <span className="font-mono">{item.dive_code} · </span> : null}
                        {singleOwnDiver && !item.dive_code
                          ? `${formatClipTime(item.effective_start_s)}–${formatClipTime(item.effective_end_s)}`
                          : singleOwnDiver
                            ? ''
                            : ([item.diver_name, item.sync_partner_name].filter(Boolean).join(' + ') || t('clipTriage.unassigned'))}
                      </span>
                      {item.auto_assigned && (
                        <span className="triage-pill border-app text-app-muted">{t('clipTriage.autoAssigned')}</span>
                      )}
                      {item.triage_status === 'rejected' && (
                        <span className="triage-pill triage-pill-red">{t('clipTriage.statusRejected')}</span>
                      )}
                      {item.triage_status === 'pending' && item.skipped_at && (
                        <span className="triage-pill border-app text-app-muted">{t('clipTriage.flashSkipped')}</span>
                      )}
                      {item.triage_status === 'kept' && !item.metadata_complete && (
                        <span className="triage-pill triage-pill-amber">{t('clipTriage.statusNeedsCode')}</span>
                      )}
                      {item.triage_status === 'kept' && item.extraction_status === 'queued' && (
                        <span className="triage-pill triage-pill-teal">{selfTriage ? t('clipTriage.selfTriage.statusPreparing') : t('clipTriage.statusQueued')}</span>
                      )}
                      {item.triage_status === 'kept' && (item.extraction_status === 'claimed' || item.extraction_status === 'extracting') && (
                        <span className="triage-pill triage-pill-teal">{selfTriage ? t('clipTriage.selfTriage.statusCutting') : t('clipTriage.statusExtracting')}</span>
                      )}
                      {item.triage_status === 'kept' && item.extraction_status === 'ready' && (
                        <span className="triage-pill triage-pill-green">{t('clipTriage.statusClipReady')}</span>
                      )}
                      {item.triage_status === 'kept' && item.extraction_status === 'published' && (
                        <span className="triage-pill triage-pill-green">{t('clipTriage.statusPublished')}</span>
                      )}
                      {item.triage_status === 'kept' && item.extraction_status === 'failed' && (
                        <span className="triage-pill triage-pill-red">{t('clipTriage.statusFailed')}</span>
                      )}
                    </div>
                    <p className="mt-1 text-xs text-app-muted">
                      {singleOwnDiver && !item.dive_code
                        ? `${item.session_title || item.session_date} · ${Math.round(item.duration_s)}s`
                        : `${item.session_title || item.session_date} · ${formatClipTime(item.effective_start_s)}–${formatClipTime(item.effective_end_s)} (${Math.round(item.duration_s)}s)`}
                      {item.triage_status === 'kept' && item.extraction_error ? ` · ${item.extraction_error}` : ''}
                    </p>
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    {item.triage_status === 'kept' && item.diver_id != null ? (
                      <>
                        <button
                          type="button"
                          className="touch-target border border-app-accent px-3 text-xs font-semibold text-app-accent"
                          onClick={() => void setTab('recent', item.id)}
                        >
                          {t('clipTriage.editDive')}
                        </button>
                        {item.dive_id == null && (!item.metadata_complete || !item.publish_requested || item.extraction_status === 'ready') && (
                          <button
                            type="button"
                            className="touch-target border border-app px-3 text-xs font-semibold text-app-text"
                            onClick={() => void setTab('incomplete', item.id)}
                          >
                            {selfTriage ? t('clipTriage.selfTriage.addDetails') : t('clipTriage.completeNow')}
                          </button>
                        )}
                      </>
                    ) : item.triage_status === 'rejected' || (item.triage_status === 'pending' && item.skipped_at) ? (
                      <button
                        type="button"
                        className="touch-target inline-flex items-center gap-1.5 border border-app px-3 text-xs text-app-muted hover:text-app-text"
                        onClick={async () => {
                          const opGen = generation.current
                          const originTab = tabRef.current
                          try {
                            await enqueueCandidateOp(item.id, () =>
                              patchClipCandidate(item.id, { triage_status: 'pending' }),
                            )
                            refreshSummary()
                            if (!mountedRef.current || opGen !== generation.current || originTab !== tabRef.current) {
                              return
                            }
                            setItems((prev) => prev.filter((it) => it.id !== item.id))
                          } catch {
                            if (mountedRef.current && opGen === generation.current) {
                              setError(t('clipTriage.saveError'))
                            }
                          }
                        }}
                      >
                        <RotateCcw size={13} aria-hidden />
                        {t('clipTriage.restore')}
                      </button>
                    ) : null}

                    {item.triage_status === 'kept' && item.extraction_status === 'failed' && (
                      <button
                        type="button"
                        className="touch-target border border-app px-3 text-xs text-app-text"
                        onClick={async () => {
                          const opGen = generation.current
                          const originTab = tabRef.current
                          try {
                            const updated = await retryClipExtraction(item.id)
                            if (!mountedRef.current || opGen !== generation.current || originTab !== tabRef.current) {
                              return
                            }
                            setItems((prev) => prev.map((it) => (it.id === updated.id ? updated : it)))
                          } catch {
                            if (mountedRef.current && opGen === generation.current) {
                              setError(t('clipTriage.saveError'))
                            }
                          }
                        }}
                      >
                        {t('sessionVideo.retry')}
                      </button>
                    )}

                    {!selfTriage && (
                      <button
                        type="button"
                        className="touch-target inline-flex items-center gap-1 border border-app px-2.5 text-xs text-app-muted hover:text-app-text"
                        title={t('clipTriage.exportGt')}
                        onClick={() => void downloadVideoGroundTruth(item.session_video_id, item.video_filename).catch(() => setError(t('clipTriage.loadError')))}
                      >
                        <Download size={13} aria-hidden />
                        {t('clipTriage.exportGtShort')}
                      </button>
                    )}
                  </div>
                </article>
              ))}
              {hasMore && (
                <button
                  type="button"
                  disabled={loadingMore}
                  onClick={() => void loadMoreItems()}
                  className="touch-target mx-auto border border-app bg-app-panel px-4 text-sm text-app-text"
                >
                  {t('clipTriage.loadMore')}
                </button>
              )}
            </>
          )}
        </div>
      )}
    </div>
  )
}
