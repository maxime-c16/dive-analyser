import PreparedVideo, { type SwapVideo } from './PreparedVideo'
import React, { useCallback, useEffect, useLayoutEffect, useRef, useState, type MutableRefObject } from 'react'
import { Clock, DownloadCloud, LogIn, RefreshCw, Video, WifiOff } from 'lucide-react'
import { Link } from 'react-router-dom'
import { createPortal } from 'react-dom'
import { useTranslation } from 'react-i18next'
import ImmersiveControls, { type FeedDragEnd } from './clip-viewer/ImmersiveControls'
import QualityMenu from './clip-viewer/QualityMenu'
import { reelsSound } from './clip-viewer/reelsSound'
import { useAuth } from '../contexts/AuthContext'
import { cachedPreview } from '../utils/mediaPreview'
import { rememberSoundRestriction, releaseDetached, retainedPlaybackSource } from '../utils/preparedPlayback'
import { dropLocalCopy, localCopyPending, localObjectUrl, localPlaybackKey, subscribeLocalClips } from '../utils/reelsMedia'
import { appleHls, hlsEngineFailed, isHlsUrl, isPlaylistUrl, playsLocalCopy, reloadMediaSource, type HlsMode } from '../utils/hlsPlayback'
import {
  NOMINAL_MBPS,
  autoHlsUrl,
  autoStartUrl,
  canAffordHq,
  canAffordRate,
  canStartOn,
  lightMbpsForVersion,
  observeMediaTransfers,
  sampleBuffering,
  subscribeThroughput,
  getQualityPreference,
  recordUnderrun,
  watchFrameDrops,
  roleOfUrl,
  roleUrl,
  setQualityPreference,
} from '../utils/playbackPolicy'
import {
  derivativeHlsUrls,
  getDerivativePlaybackUrl,
  getMediaStatus,
  getPlaybackUrlFromStatus,
  getPreviewPlaybackUrl,
  getOriginalPlaybackUrl,
  getPosterUrlFromStatus,
  requestMedia as requestMediaRendition,
  type MediaStatus,
} from '../services/mediaApi'

/**
 * Frontend transport-failure policy (backend lifecycle semantics untouched):
 *
 * - Initial status lookup: bounded automatic retries, then a terminal
 *   retryable-error state with a manual "Retry status check" action.
 *   A failed status GET never submits a preparation request.
 * - Active preparation polling: one or more transport failures preserve the
 *   last known authoritative state and surface a "connection interrupted"
 *   notice; after MAX_POLL_FAILURES consecutive failures the automatic loop
 *   stops and a manual "Check status again" action is offered. No endless
 *   spinner while errors are silently swallowed.
 * - A legitimate long-running preparation is never marked failed; after
 *   LONG_PREPARATION_MS the presentation honestly becomes "Still preparing
 *   this clip" with an explicit "Check status now" affordance. No invented
 *   progress percentages, no job cancellation.
 * - Transport retry actions only re-run the status lookup. "Prepare clip" /
 *   "Retry prepare" remain explicit user actions and are guarded against
 *   duplicate submission.
 */

export const INITIAL_STATUS_ATTEMPTS = 3
export const INITIAL_STATUS_RETRY_DELAY_MS = 600
export const MAX_POLL_FAILURES = 5
export const MEDIA_POLL_INTERVAL_MS = 3000
export const LONG_PREPARATION_MS = 90_000
/** Silent reloads of an expired grant or dropped connection per clip. */
export const MAX_AUTO_RECOVERIES = 2
/** A prepared HQ element that cannot play through by then is dropped. */
export const BACKGROUND_UPGRADE_TIMEOUT_MS = 20_000
/** Auto steps down after two stalls in this window, or one long stall. */
export const STALL_WINDOW_MS = 20_000
export const LONG_STALL_MS = 2_000
/** A role-started clip fetches status after its first frame, or after this. */
export const STATUS_DEFER_MS = 2_500
/**
 * A scroll gesture ends after this long without a scroll event (the
 * `scrollend` event ends it sooner where the browser supports it).
 */
export const SCROLL_IDLE_MS = 200
/**
 * A clip whose whole file is on its way waits for it (streaming it as well
 * would split the link between two copies). Past this, it streams instead.
 */
export const LOCAL_COPY_WAIT_MS = 8_000

type QualityKey = 'preview' | 'light' | 'hq' | 'original'
/** Where the viewer was when a source is replaced: restored on its metadata. */
type Continuity = { time: number; playing: boolean }
/** A deliberate user play ('play') or pause ('pause'), from any control surface. */
export type UserPlaybackIntent = (intent: 'play' | 'pause') => void

const ACTIVE_PREPARATION_STATES = [
  'queued',
  'waiting_for_mac',
  'claimed',
  'materializing',
  'exporting',
  'transcoding',
  'uploading',
  'verifying',
]

type Phase =
  | { kind: 'checking' }
  | { kind: 'ready'; src: string; originalSrc?: string | null }
  | { kind: 'preparing'; state: string; longRunning: boolean; stopped: boolean }
  | { kind: 'prepare-failed'; message: string | null; fallback: 'prepareFailed' | 'requestFailed' }
  | { kind: 'not-cached' }
  | { kind: 'transport-failed' }

// Feature detection for the first-frame presentation API (Safari/iOS).
type FrameCallbackVideo = HTMLVideoElement & {
  requestVideoFrameCallback?: (callback: (now: number) => void) => number
  cancelVideoFrameCallback?: (handle: number) => void
}

const MEDIA_ERR_NETWORK = 2
const SLOW_LOAD_MS = 10_000
const MEDIA_ERR_SRC_NOT_SUPPORTED = 4

/** Start playback where policy allows; a refusal leaves the play button. */
function safePlay(video: HTMLVideoElement) {
  try {
    const attempt = video.play()
    if (attempt && typeof attempt.catch === 'function') attempt.catch(() => {})
  } catch {
    /* leave the native affordance */
  }
}

function preparationLabel(state: string) {
  return state.replace(/_/g, ' ')
}

/** Auto's upgrade of this clip, still loaded from an earlier visit. */
function retainedUpgrade(videoUuid: string, immersive: boolean): string | null {
  return immersive && videoUuid && getQualityPreference() === 'auto' ? retainedPlaybackSource(videoUuid) : null
}

function playbackSeed(videoUuid: string) {
  const seed = videoUuid ? cachedPreview(videoUuid) : undefined
  // Older tile batches did not identify the rendition. Never start an
  // untyped URL before status distinguishes a proxy from an original.
  return seed?.playbackUrl && !seed.playbackResolved
    ? { ...seed, playbackUrl: null } : seed
}

const PREPARATION_STATE_KEYS = ACTIVE_PREPARATION_STATES
// Backend preparation states grouped into the three steps the viewer names.
const PREPARATION_STEPS = [
  ['queued', 'waiting_for_mac', 'claimed', 'materializing'],
  ['exporting', 'transcoding'],
  ['uploading', 'verifying'],
]

interface DiveVideoPlayerProps {
  diveCode: string
  height: string
  videoUuid: string
  playbackRate?: number
  /** Immersive viewer only: lets the transport row offer the speed control. */
  onPlaybackRateChange?: (rate: number) => void
  immersive?: boolean
  onAspectRatioChange?: (ratio: number) => void
  onLike?: () => void
  onNavigate?: (direction: -1 | 1) => void
  dragEnabled?: boolean
  onDragUpdate?: (dy: number) => void
  onDragEnd?: (result: FeedDragEnd) => void
  onPinchStart?: () => void
  onPinchUpdate?: (ratio: number, center: { x: number; y: number }) => void
  onPinchEnd?: (cancelled: boolean) => void
  /** A single tap on the immersive surface: true when the owner used it (see ImmersiveControls). */
  onTapAt?: (x: number, y: number) => boolean
  /** Auto-hiding HUD: real paused-state changes from the immersive player. */
  onHudPauseChange?: (paused: boolean) => void
  /** Auto-hiding HUD: the immersive player's sustained press (2× hold). */
  onHudPressChange?: (pressing: boolean) => void
  /**
   * Filled with the intent reporter while mounted, nulled on unmount (the
   * PreparedVideo swapRef pattern): the viewer's own keyboard transport
   * (space) sits outside this component and reports user play/pause intent
   * through it, so the user-pause latch covers every interaction the
   * player supports.
   */
  intentRef?: MutableRefObject<UserPlaybackIntent | null>
  /** Instagram Reels layout for the phone clip viewer (see ImmersiveControls). */
  reels?: boolean
  /**
   * Reels: the quality and prepare-clip controls live in the viewer's "more"
   * sheet. While that sheet is open it passes its slot; otherwise they hide.
   */
  qualitySlot?: HTMLElement | null
  /** Reels: the next clip starts at the end instead of a loop. */
  autoScroll?: boolean
  /** Reels: where the sound button goes while a sheet is open. */
  sheetMuteSlot?: HTMLElement | null
  /**
   * The element on screen once it has presented this clip's first frame (and
   * again after a source swap), then null when it goes. Lets a feed measure
   * actual exposure instead of delivery.
   */
  onUserSeek?: (video: HTMLVideoElement, target: number, source: number) => void
  onPresentedVideo?: (video: HTMLVideoElement | null) => void
}

function DiveVideoPlayer({ diveCode, height, videoUuid, playbackRate = 1, onPlaybackRateChange, immersive = false, onAspectRatioChange, onLike = () => {}, onNavigate = () => {}, dragEnabled = false, onDragUpdate, onDragEnd, onPinchStart, onPinchUpdate, onPinchEnd, onTapAt, onHudPauseChange, onHudPressChange, intentRef, reels = false, qualitySlot = null, autoScroll = false, sheetMuteSlot = null, onPresentedVideo, onUserSeek }: DiveVideoPlayerProps) {
  const { t } = useTranslation()
  const videoRef = useRef<HTMLVideoElement>(null)
  const soundRef = useRef<HTMLVideoElement>(null)
  const [videoEpoch, setVideoEpoch] = useState(0)
  const handleVideoChange = useCallback(() => setVideoEpoch(epoch => epoch + 1), [])
  const { user, checking: authChecking } = useAuth()

  // First-paint seed: the shared media-preview cache (warmed by Library
  // tiles and the viewer's neighbor warm-up) is applied in the state
  // initializers, so the very first render already carries the cached poster
  // and playback URL instead of a checking spinner or a black frame. The
  // authoritative status lookup below still runs and stays the lifecycle
  // authority — the seed only decides what the first paint shows.
  const initialSeed = playbackSeed(videoUuid)
  // Auto start: the immersive viewer starts on the durable Light by role
  // (no status round-trip) when the library hinted it is ready.
  // A clip already downloaded whole plays from memory, ahead of anything else.
  const initialLocal = immersive && videoUuid ? localPlaybackKey(videoUuid) : null
  const initialRetained = initialLocal ?? retainedUpgrade(videoUuid, immersive)
  const initialAwait = immersive && !!videoUuid && !initialLocal && localCopyPending(videoUuid)
  const initialAutoStart = immersive && !initialRetained && !initialAwait ? autoStartUrl(videoUuid, cachedPreview(videoUuid)?.startRole, cachedPreview(videoUuid)?.startLightVersion, cachedPreview(videoUuid)?.startHls) : null
  const autoStartRef = useRef<string | null>(initialAutoStart)
  const [phase, setPhase] = useState<Phase>(() =>
    initialRetained
      ? { kind: 'ready', src: initialRetained, originalSrc: initialSeed?.originalPlaybackUrl }
      : initialAwait
      ? { kind: 'checking' }
      : videoUuid && initialAutoStart
      ? { kind: 'ready', src: initialAutoStart, originalSrc: initialSeed?.originalPlaybackUrl }
      : videoUuid && initialSeed?.playbackUrl
      ? { kind: 'ready', src: initialSeed.playbackUrl, originalSrc: initialSeed.originalPlaybackUrl }
      : { kind: 'checking' },
  )
  const phaseRef = useRef(phase)
  phaseRef.current = phase
  // Waiting for this clip's whole file (see LOCAL_COPY_WAIT_MS); a status that
  // lands meanwhile is kept for the case where the copy never comes.
  const [awaitingLocal, setAwaitingLocal] = useState(initialAwait)
  const awaitingLocalRef = useRef(initialAwait)
  awaitingLocalRef.current = awaitingLocal
  const deferredReadyRef = useRef<{ src: string; originalSrc?: string | null } | null>(null)
  const [prepareFailed, setPrepareFailed] = useState(false)
  const stillRef = useRef<HTMLVideoElement>(null)
  useEffect(() => setPrepareFailed(false), [videoUuid])
  const [stale, setStale] = useState(false)
  const [posterSrc, setPosterSrc] = useState<string | null>(() =>
    videoUuid ? initialSeed?.posterUrl ?? null : null,
  )
  const [posterFailed, setPosterFailed] = useState(false)
  const [canRequest, setCanRequest] = useState(false)
  const [decodeError, setDecodeError] = useState(false)
  useEffect(() => {
    if (immersive && (phase.kind !== 'ready' || decodeError)) {
      onHudPauseChange?.(true)
    }
  }, [immersive, phase.kind, decodeError, onHudPauseChange])
  const [previewSrc, setPreviewSrc] = useState<string | null>(() => initialSeed?.previewPlaybackUrl ?? null)
  // Lite: the metro rendition, the floor when Light stalls.
  const [liteSrc, setLiteSrc] = useState<string | null>(null)
  const [lightSrc, setLightSrc] = useState<string | null>(null)
  const [hqSrc, setHqSrc] = useState<string | null>(null)
  // Adaptive HLS for this clip: the server's mode (null = none), and whether
  // it already failed here (the clip then stays on its progressive files).
  const hlsModeRef = useRef<HlsMode | null>(null)
  // A fallback stays put through the rest of this clip. A download burst
  // from a neighboring video must not immediately reverse it.
  const steppedDown = useRef(false)
  // A lighter rendition prepared off-screen after dropped frames: it takes
  // over at the next loop or pause, like an upgrade, never by a reload.
  const [decodeDown, setDecodeDown] = useState<string | null>(null)
  const hlsFailedRef = useRef<string | null>(null)
  // Rendition the adaptive stream currently shows (from the frame size).
  const [hlsLevel, setHlsLevel] = useState<'preview' | 'light' | 'hq'>('light')
  // The viewer's explicit rendition choice; null = the backend's start source.
  const choiceRef = useRef<QualityKey | null>(null)
  const presentedSourceRef = useRef<{ uuid: string; src: string } | null>(null)
  const uuidRef = useRef(videoUuid)
  uuidRef.current = videoUuid
  // Position and play intent carried across quality switches and reloads.
  const resumeRef = useRef<Continuity | null>(null)
  const playingIntentRef = useRef(false)
  const recoveriesRef = useRef(0)
  const [recovering, setRecovering] = useState(false)
  const lookupRef = useRef<{ uuid: string; epoch: number } | null>(null)
  // A clip started by role needs no status before its first frame: the
  // lookup waits (bounded) so it does not compete with the grant and bytes
  // on the single-worker backend. The quality menu fills in when it lands.
  const statusGateRef = useRef<{ promise: Promise<void>; release: () => void } | null>(null)
  const releaseStatusGate = useCallback(() => {
    statusGateRef.current?.release()
    statusGateRef.current = null
  }, [])
  const [statusUnknown, setStatusUnknown] = useState(false)
  const [isRequesting, setIsRequesting] = useState(false)
  const [retryEpoch, setRetryEpoch] = useState(0)
  // Re-render when the quality choice or network estimate changes.
  const [, setPolicyTick] = useState(0)
  const bumpPolicy = useCallback(() => setPolicyTick(tick => tick + 1), [])
  // Background quality swap (immersive): PreparedVideo fills swapRef; the
  // prepared HQ element lives in backgroundRef until adopted or released.
  const swapRef = useRef<SwapVideo | null>(null)
  const backgroundRef = useRef<{ video: HTMLVideoElement; dispose: () => void } | null>(null)
  // The element a background swap just adopted: its metadata replay must not
  // run the startup autoplay (it would resume a clip the viewer paused).
  const adoptedRef = useRef<HTMLVideoElement | null>(null)
  const cancelBackground = useCallback(() => {
    const background = backgroundRef.current
    backgroundRef.current = null
    background?.dispose()
  }, [])
  // Light bitrate of this clip's package (v1 uncapped vs v2 capped).
  const lightMbpsRef = useRef(2.7)
  // Proxy bitrate: 720p ~1.1 Mbps, legacy 360p ~0.25 Mbps. Unknown counts as
  // the low one so the network estimate can only err on the safe side.
  const previewMbpsRef = useRef(NOMINAL_MBPS.preview360)

  // Load identity of the first-frame gate: the ready source itself. Any
  // identity change — source switch, leaving or re-entering ready, A→B→A —
  // opens a new generation whose presentation flag is reset synchronously
  // during this render (pre-paint), so a new load cycle can never be
  // mistaken for the already-presented one and drop its cover. A
  // decode-failure cycle resolves to null: entering the error state itself
  // changes nothing behind the error overlay; the deliberate retry re-arms
  // the gate and performs the real element restart.
  const gateKey = phase.kind === 'ready' && !decodeError ? phase.src : null
  const [gate, setGate] = useState(() => ({ key: gateKey, presented: false }))
  if (gate.key !== gateKey) {
    setGate({ key: gateKey, presented: false })
  }
  const framePresented = phase.kind === 'ready' && gate.presented && gate.key === gateKey
  const presentedVideoRef = useRef(onPresentedVideo)
  presentedVideoRef.current = onPresentedVideo
  useEffect(() => {
    const report = presentedVideoRef.current
    if (!report) return
    report(framePresented ? videoRef.current : null)
    return () => report(null)
  }, [framePresented, videoEpoch])
  useEffect(() => {
    if (phase.kind === 'ready' && framePresented) presentedSourceRef.current = { uuid: videoUuid, src: phase.src }
  }, [videoUuid, phase, framePresented])
  // The viewer's clip goes first: PreparedVideo holds neighbor warming from
  // mount until this clip presents, fails, or unmounts (owner-scoped).
  const warmupDone = framePresented || decodeError || phase.kind === 'transport-failed'
    || phase.kind === 'prepare-failed' || phase.kind === 'not-cached'
  useEffect(() => {
    if (warmupDone) releaseStatusGate()
  }, [warmupDone, releaseStatusGate])

  useEffect(() => {
    const seed = playbackSeed(videoUuid)
    // A manual choice from an earlier clip in this tab still applies.
    const preference = getQualityPreference()
    choiceRef.current = preference === 'auto' ? null : preference
    // A retained upgrade was presented on the earlier visit: revalidation keeps it.
    const retained = (immersive ? localPlaybackKey(videoUuid) : null) ?? retainedUpgrade(videoUuid, immersive)
    presentedSourceRef.current = retained ? { uuid: videoUuid, src: retained } : null
    hlsModeRef.current = seed?.startHls ?? null
    hlsFailedRef.current = null
    steppedDown.current = false
    setDecodeDown(null)
    setHlsLevel('light')
    cancelBackground()
    resumeRef.current = null
    playingIntentRef.current = false
    pendingResumeRef.current = false
    recoveriesRef.current = 0
    setRecovering(false)
    setPreviewSrc(seed?.previewPlaybackUrl ?? null)
    setLiteSrc(null)
    setLightSrc(null)
    setHqSrc(null)
  }, [videoUuid, immersive, cancelBackground])
  useEffect(() => cancelBackground, [cancelBackground])
  const failuresRef = useRef(0)
  const preparingSinceRef = useRef<number | null>(null)
  const lastPreparingStateRef = useRef<string | null>(null)
  const requestingRef = useRef(false)
  // Startup-only autoplay guards: the canplay retry must never override an
  // intentional pause (e.g. a later canplay after seeking).
  const hasPlayedRef = useRef(false)
  const userPausedRef = useRef(false)
  // Same-URL decode retry only: the next armed load generation must restart
  // the element for real (React would not reload an unchanged src).
  const needsRestartRef = useRef(false)
  // True only while the element is muted by OUR autoplay fallback below —
  // cleared the moment sound returns by any path, so a later user gesture
  // can restore sound-by-default without ever fighting an intentional mute.
  const [autoMuted, setAutoMuted] = useState(false)

  // ---- User-intent latch and scroll-gesture deferral ----
  //
  // A deliberate pause (transport button, surface tap, space) must hold
  // against every programmatic start until the user plays again or the
  // clip changes. userPausedRef is therefore set ONLY by reported user
  // intent — never by a pause event alone, which fires for programmatic
  // pauses too (recoveries, source replacements, background swaps) and
  // must keep its auto-resume.
  //
  // While the viewer holds a scrollbar (or any scrolling is in flight), a
  // programmatic start is deferred to the gesture's end — `scrollend`
  // where supported, else SCROLL_IDLE_MS without a scroll event — so a
  // mid-drag re-play can never fight the scrolling. One pending flag, so
  // rapid scroll bursts never stack queued starts.
  const scrollGestureRef = useRef(false)
  const scrollIdleRef = useRef<number | null>(null)
  /** A programmatic start deferred to the end of the scroll gesture. */
  const pendingResumeRef = useRef(false)
  /** The queued start came from the muted fallback: the flush replays it
   * directly instead of re-entering the full unmuted-first attempt. */
  const deferredStartRef = useRef(false)
  /** The gesture-end routine, assignable from the scroll effect and callable
   * by paths that arm the idle flush without an open gesture. */
  const endGestureRef = useRef<() => void>(() => {})

  const playAttempt = useRef(0)
  const reportUserPlaybackIntent = useCallback((intent: 'play' | 'pause') => {
    playAttempt.current++
    userPausedRef.current = intent === 'pause'
    // An explicit user action supersedes a start queued by the scroll
    // deferral: the gesture's end must never play behind a fresh decision.
    pendingResumeRef.current = false
    deferredStartRef.current = false
  }, [])
  useEffect(() => {
    if (!intentRef) return
    intentRef.current = reportUserPlaybackIntent
    return () => { intentRef.current = null }
  }, [intentRef, reportUserPlaybackIntent])
  /** Deferred starts flush here, at the end of the gesture. */
  const flushResumeRef = useRef<() => void>(() => {})

  const applyStatus = useCallback((data: MediaStatus) => {
    setStatusUnknown(false)
    setCanRequest(Boolean(data.can_request))
    // Apple's player: each durable rendition through its own playlist.
    const appleUrls = appleHls() && hlsFailedRef.current !== videoUuid ? derivativeHlsUrls(data) : new Map<string, string>()
    const forPlayer = (url: string | null) => (url && appleUrls.get(url)) || url
    const previewUrl = forPlayer(getPreviewPlaybackUrl(data))
    const hqUrl = forPlayer(getDerivativePlaybackUrl(data, 'hq'))
    const lightUrl = forPlayer(getDerivativePlaybackUrl(data, 'light'))
    const liteUrl = forPlayer(getDerivativePlaybackUrl(data, 'lite'))
    const originalUrl = getOriginalPlaybackUrl(data)
    setPreviewSrc(previewUrl)
    setLiteSrc(liteUrl)
    setLightSrc(lightUrl)
    setHqSrc(hqUrl)
    setPosterSrc(getPosterUrlFromStatus(data))

    const playbackUrl = forPlayer(getPlaybackUrlFromStatus(data, immersive))
    if (data.status === 'ready' && playbackUrl) {
      preparingSinceRef.current = null
      lastPreparingStateRef.current = null
      const choiceUrls: Record<QualityKey, string | null> = { preview: previewUrl, light: lightUrl, hq: hqUrl, original: originalUrl }
      lightMbpsRef.current = lightMbpsForVersion(data.derivatives?.transform_version ?? 'ffmpeg-h264-web-v2')
      previewMbpsRef.current = data.cache_entries?.some(entry => entry.rendition === 'proxy_720p' && entry.playback_url === previewUrl)
        ? NOMINAL_MBPS.preview : NOMINAL_MBPS.preview360
      const autoQuality = choiceRef.current === null && getQualityPreference() === 'auto'
      hlsModeRef.current = data.derivatives?.hls ?? null
      // Auto prefers the adaptive stream (the browser switches Light/HQ
      // mid-play); otherwise it starts on durable Light when the network can
      // carry THIS Light's bitrate. The small proxy stays the weak-network start.
      // A weak link (metro) starts on Lite when the clip has one.
      const hlsStart = immersive && autoQuality && lightUrl && hlsFailedRef.current !== videoUuid
        ? autoHlsUrl(videoUuid, hlsModeRef.current, Boolean(liteUrl)) : null
      const startUrl = hlsStart ?? (immersive && autoQuality && lightUrl && canStartOn(lightMbpsRef.current) ? lightUrl
        : immersive && autoQuality && liteUrl ? liteUrl : playbackUrl)
      let chosen = (choiceRef.current && choiceUrls[choiceRef.current]) || startUrl
      const autoStart = autoStartRef.current
      if (autoStart && !lightUrl) autoStartRef.current = null
      // The adaptive stream already loading stays (whichever variant it listed first).
      else if (autoStart && isHlsUrl(autoStart) && hlsStart) chosen = autoStart
      // The role URL already loading IS the durable Light: never reload it,
      // unless this player has Light's faster playlist.
      else if (autoStart && roleOfUrl(autoStart) === 'light' && (autoQuality || choiceRef.current === 'light') && !isPlaylistUrl(lightUrl)) chosen = autoStart
      const local = immersive ? localPlaybackKey(videoUuid) : null
      if (local && (autoQuality || chosen === local)) chosen = local
      const presented = presentedSourceRef.current
      const previewChoices = [previewUrl, ...data.cache_entries?.filter(entry => entry.rendition.startsWith('proxy_')).map(entry => entry.playback_url) || []].filter((url): url is string => !!url)
      // Revalidation never replaces an already presented, still available source.
      // D5 is an explicit quality option: no risky mid-playback automatic swap.
      if (presented?.uuid === videoUuid) {
        const preservable = [originalUrl, lightUrl, hqUrl, liteUrl, playbackUrl, ...previewChoices,
          lightUrl ? roleUrl(videoUuid, 'light') : null, hqUrl ? roleUrl(videoUuid, 'hq') : null]
        if (preservable.includes(presented.src) || (hlsStart && isHlsUrl(presented.src))) chosen = presented.src
      }
      if (awaitingLocalRef.current) {
        deferredReadyRef.current = { src: chosen, originalSrc: originalUrl }
        return
      }
      setPhase({ kind: 'ready', src: chosen, originalSrc: originalUrl })
      return
    }

    if (ACTIVE_PREPARATION_STATES.includes(data.status)) {
      if (preparingSinceRef.current === null) preparingSinceRef.current = Date.now()
      const longRunning =
        preparingSinceRef.current !== null &&
        Date.now() - preparingSinceRef.current > LONG_PREPARATION_MS
      lastPreparingStateRef.current = data.status
      setPhase({ kind: 'preparing', state: data.status, longRunning, stopped: false })
      return
    }

    if (data.status === 'failed' || data.status === 'unavailable') {
      preparingSinceRef.current = null
      lastPreparingStateRef.current = null
      setPhase({
        kind: 'prepare-failed',
        message: data.job?.last_error || null,
        fallback: 'prepareFailed',
      })
      return
    }

    preparingSinceRef.current = null
    lastPreparingStateRef.current = null
    setPhase({ kind: 'not-cached' })
  }, [immersive, videoUuid])

  // Initial status lookup with a bounded automatic retry window. Terminal
  // transport failure is actionable (manual retry) — never an endless
  // spinner, and never an automatic preparation request.
  //
  // Fast path: the shared media-preview cache usually already knows this
  // clip (Library tiles and the viewer's neighbor warm-up both resolve
  // statuses there). A known poster and playback URL are applied
  // immediately, before the status GET resolves, so playback starts in
  // parallel with the authoritative revalidation instead of after it.
  // The backend status remains the lifecycle authority and still rewrites
  // or corrects the seeded phase when it responds.
  useEffect(() => {
    let cancelled = false
    failuresRef.current = 0
    const previous = lookupRef.current
    lookupRef.current = { uuid: videoUuid, epoch: retryEpoch }
    // A retry of the same clip re-checks status only: the presented source,
    // quality choice and position stay; applyStatus keeps what still works.
    const isRetry = previous?.uuid === videoUuid && previous.epoch !== retryEpoch
    if (isRetry) {
      setStatusUnknown(false)
      setPhase((prev) => (prev.kind === 'transport-failed' ? { kind: 'checking' } : prev))
    } else {
    hasPlayedRef.current = false
    userPausedRef.current = false
    pendingResumeRef.current = false
    deferredStartRef.current = false
    setStale(false)
    setDecodeError(false)
    setPosterSrc(null)
    setStatusUnknown(false)
    setAutoMuted(false)

    const seed = playbackSeed(videoUuid)
    setPreviewSrc(seed?.previewPlaybackUrl ?? null)
    setLiteSrc(null)
    if (seed?.posterUrl) setPosterSrc(seed.posterUrl)
    const local = immersive ? localPlaybackKey(videoUuid) : null
    const retained = local ?? retainedUpgrade(videoUuid, immersive)
    const awaiting = immersive && !local && localCopyPending(videoUuid)
    awaitingLocalRef.current = awaiting
    deferredReadyRef.current = null
    setAwaitingLocal(awaiting)
    const autoStart = immersive && !retained && !awaiting ? autoStartUrl(videoUuid, cachedPreview(videoUuid)?.startRole, cachedPreview(videoUuid)?.startLightVersion, cachedPreview(videoUuid)?.startHls) : null
    autoStartRef.current = autoStart
    if (retained) {
      preparingSinceRef.current = null
      lastPreparingStateRef.current = null
      setPhase({ kind: 'ready', src: retained, originalSrc: seed?.originalPlaybackUrl })
      if (local) {
        // Nothing to fetch before the first frame: status (quality menu) waits for it.
        let release!: () => void
        const promise = new Promise<void>(done => { release = done })
        const timer = window.setTimeout(release, STATUS_DEFER_MS)
        statusGateRef.current = { promise, release: () => { window.clearTimeout(timer); release() } }
      }
    } else if (awaiting) {
      setPhase({ kind: 'checking' })
    } else if (autoStart) {
      preparingSinceRef.current = null
      lastPreparingStateRef.current = null
      setPhase({ kind: 'ready', src: autoStart, originalSrc: seed?.originalPlaybackUrl })
      let release!: () => void
      const promise = new Promise<void>(done => { release = done })
      const timer = window.setTimeout(release, STATUS_DEFER_MS)
      statusGateRef.current = { promise, release: () => { window.clearTimeout(timer); release() } }
    } else if (seed?.playbackUrl) {
      // Seeding the ready phase with a previously issued playback URL
      // never creates preparation work and never overrides backend state:
      // the authoritative status lookup below still runs and applies.
      preparingSinceRef.current = null
      lastPreparingStateRef.current = null
      setPhase({ kind: 'ready', src: seed.playbackUrl, originalSrc: seed.originalPlaybackUrl })
    } else {
      setPhase({ kind: 'checking' })
    }
    }

    const run = async (attempt: number) => {
      try {
        const gate = attempt === 1 ? statusGateRef.current : null
        if (gate) await gate.promise
        if (cancelled) return
        const data = await getMediaStatus(videoUuid)
        if (cancelled) return
        applyStatus(data)
      } catch {
        if (cancelled) return
        if (attempt < INITIAL_STATUS_ATTEMPTS) {
          window.setTimeout(() => {
            if (!cancelled) run(attempt + 1)
          }, INITIAL_STATUS_RETRY_DELAY_MS * attempt)
        } else {
          // A windowed transport failure after a seeded playback must not
          // swallow the warm clip (bytes it was served earlier were valid)
          // nor strand the viewer in an unreachable overlay: keep the
          // playback and surface the failed lookup separately, actionable.
          setPhase((prev) => (prev.kind === 'ready' ? prev : { kind: 'transport-failed' }))
          setStatusUnknown(true)
        }
      }
    }
    run(1)
    return () => {
      cancelled = true
      releaseStatusGate()
    }
  }, [videoUuid, retryEpoch, applyStatus, releaseStatusGate])

  // Status polling while the backend reports a legitimate active
  // preparation state. Transport failures and backend lifecycle state are
  // different concepts: transient failures preserve the last known state;
  // consecutive failures terminalize the automatic loop.
  const isPreparing = phase.kind === 'preparing'
  const pollStopped = phase.kind === 'preparing' && phase.stopped

  useEffect(() => {
    if (!isPreparing || pollStopped) return
    let alive = true
    const tick = async () => {
      try {
        const data = await getMediaStatus(videoUuid)
        if (!alive) return
        failuresRef.current = 0
        setStale(false)
        applyStatus(data)
      } catch {
        if (!alive) return
        failuresRef.current += 1
        if (failuresRef.current >= MAX_POLL_FAILURES) {
          setStale(false)
          setPhase((prev) =>
            prev.kind === 'preparing' ? { ...prev, stopped: true } : prev,
          )
        } else {
          setStale(true)
        }
      }
    }
    const timer = window.setInterval(tick, MEDIA_POLL_INTERVAL_MS)
    return () => {
      alive = false
      window.clearInterval(timer)
    }
  }, [isPreparing, pollStopped, videoUuid, applyStatus])

  // The whole file is coming: start on it the moment it lands. If it fails,
  // turns out unreadable or takes too long, play what the status offered.
  useEffect(() => {
    if (!awaitingLocal) return
    let done = false
    const stream = () => {
      done = true
      awaitingLocalRef.current = false
      setAwaitingLocal(false)
      const deferred = deferredReadyRef.current
      if (deferred) setPhase({ kind: 'ready', ...deferred })
    }
    const settle = () => {
      if (done) return
      const key = localPlaybackKey(videoUuid)
      if (key) {
        done = true
        awaitingLocalRef.current = false
        setAwaitingLocal(false)
        presentedSourceRef.current = null
        setPhase(prev => ({ kind: 'ready', src: key, originalSrc: deferredReadyRef.current?.originalSrc ?? (prev.kind === 'ready' ? prev.originalSrc : null) }))
      } else if (!localCopyPending(videoUuid)) stream()
    }
    settle()
    const unsubscribe = subscribeLocalClips(settle)
    const timer = window.setTimeout(() => { if (!done) stream() }, LOCAL_COPY_WAIT_MS)
    return () => {
      unsubscribe()
      window.clearTimeout(timer)
    }
  }, [awaitingLocal, videoUuid])

  // A failed poster image only fails once per URL; a corrected status
  // re-arms the image element.
  useEffect(() => {
    setPosterFailed(false)
  }, [posterSrc])

  // First-frame presentation gate. The incoming-clip cover stays up until
  // THIS clip's current source presents a decoded frame — requestVideoFrameCallback
  // when the browser offers it, with loadeddata/canplay (HAVE_CURRENT_DATA)
  // and real-playback (playing/timeupdate) backstops that ALSO apply on the
  // rVFC path. A single one-shot frame callback must never be the only
  // reveal signal: autoplay blocks, background tabs and browser quirks can
  // all leave a registered callback unfired while the element already holds
  // decodable data — or is outright playing behind the cover. Reveal signals
  // are scoped to the load identity: a source change or unmount cancels the
  // pending registration and detaches the listeners, so a late callback or
  // event can never reveal another generation's cover. A paused element that
  // already holds decodable data has presented that frame (e.g. blocked
  // autoplay), so the readiness check backstops the callback path on every
  // media event, not just at arm time.
  //
  // Deliberately no video.load() here: setting the src attribute already
  // starts resource selection, and an explicit restart would abort the
  // in-flight native load (and its autoplay) on every open, delaying the
  // first frame. Only a deliberate same-URL decode retry restarts the
  // element (needsRestartRef); source switches reload implicitly via src.
  useLayoutEffect(() => {
    if (!gateKey) return
    const video = videoRef.current
    if (!video) return
    if (needsRestartRef.current) {
      needsRestartRef.current = false
      reloadMediaSource(video)
    }
    let cancelled = false
    let raf = 0
    let handle: number | undefined
    // HAVE_CURRENT_DATA: the frame at the current position is decodable.
    // One compositor frame is granted before the cover is dropped.
    const dataReady = () => video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA
    const reveal = () => {
      // Identity-guarded: a late callback from an earlier generation cannot
      // flip the current gate even if cancellation ever missed it.
      if (!cancelled) {
        setGate((current) =>
          current.key === gateKey ? { key: current.key, presented: true } : current,
        )
      }
    }
    const revealViaCompositor = () => {
      if (typeof requestAnimationFrame === 'function') {
        raf = requestAnimationFrame(() => {
          if (!cancelled) reveal()
        })
      } else {
        reveal()
      }
    }
    const requestFrame = (video as FrameCallbackVideo).requestVideoFrameCallback?.bind(video)
    if (typeof requestFrame === 'function') {
      handle = requestFrame(() => reveal())
    }
    // Decodable-data signals: cover the rVFC path too, so a callback that
    // never fires (blocked autoplay, background tab, browser quirk) cannot
    // strand the cover over a ready element.
    const onDataSignal = () => {
      if (dataReady()) revealViaCompositor()
    }
    // Real-playback signals: a playing element IS presenting frames by
    // definition. The cover must never sit over a video that plays behind
    // it, even if every frame callback and readiness probe failed.
    const onPlaybackSignal = () => {
      if (!video.ended) reveal()
    }
    video.addEventListener('loadeddata', onDataSignal)
    video.addEventListener('canplay', onDataSignal)
    video.addEventListener('playing', onPlaybackSignal)
    video.addEventListener('timeupdate', onPlaybackSignal)
    if (dataReady()) revealViaCompositor()
    return () => {
      cancelled = true
      if (raf) cancelAnimationFrame(raf)
      if (handle !== undefined) {
        (video as FrameCallbackVideo).cancelVideoFrameCallback?.(handle)
      }
      video.removeEventListener('loadeddata', onDataSignal)
      video.removeEventListener('canplay', onDataSignal)
      video.removeEventListener('playing', onPlaybackSignal)
      video.removeEventListener('timeupdate', onPlaybackSignal)
    }
  }, [gateKey, videoEpoch])

  // Keep the requested playback speed applied across source loads and changes.
  useEffect(() => {
    const video = videoRef.current
    if (video) {
      video.playbackRate = playbackRate
      if (soundRef.current) soundRef.current.playbackRate = playbackRate
    }
  }, [playbackRate, phase.kind, videoEpoch])

  // Manual re-check of media status. Status lookup only — never a
  // preparation request.
  const retryStatusCheck = () => setRetryEpoch((epoch) => epoch + 1)

  // Explicit user action: request preparation via the authoritative
  // endpoint (only where can_request allows it). Guarded against duplicate
  // submission from double-click, rerender, or repeated retries.
  const requestMedia = async () => {
    if (requestingRef.current) return
    setPrepareFailed(false)
    requestingRef.current = true
    setIsRequesting(true)
    const uuid = videoUuid
    try {
      const data = await requestMediaRendition(uuid, 'proxy_720p')
      // The viewer may have moved to another clip while the request ran.
      if (uuidRef.current === uuid) applyStatus(data)
    } catch {
      if (uuidRef.current !== uuid) return
      // An optional lighter rendition failed: the playing original stays.
      if (phaseRef.current.kind === 'ready') {
        setPrepareFailed(true)
        return
      }
      setPhase({
        kind: 'prepare-failed',
        message: null,
        fallback: 'requestFailed',
      })
    } finally {
      requestingRef.current = false
      setIsRequesting(false)
    }
  }

  // Autoplay with sound is blocked by browsers until the user has interacted
  // with the domain (NotAllowedError). Since the clip source arrives
  // asynchronously (after the media-status lookup), the autoPlay attribute
  // alone never starts playback — and the previous fire-and-forget play()
  // left the clip paused when sound was blocked. Try with sound first to
  // preserve sound-by-default, then fall back to muted autoplay so the clip
  // still starts. A muted fallback arms sound restoration on the next user
  // gesture (see below), so scrolled-to clips don't stay muted forever.
  const attemptImmersiveAutoplay = (video: HTMLVideoElement) => {
    // The user-intent latch: a deliberate pause holds until the user plays.
    if (userPausedRef.current) return
    // Mid-scroll gesture (scrollbar drag, wheel or key scroll): defer the
    // start to the gesture's end instead of fighting the viewer's scrolling.
    if (scrollGestureRef.current) {
      pendingResumeRef.current = true
      return
    }
    const id = ++playAttempt.current
    const source = phaseRef.current
    try {
      const attempt = video.play()
      if (attempt && typeof attempt.catch === 'function') {
        attempt.catch((error: unknown) => {
          // A late rejection must never silence a newer start, a user action,
          // or a different clip hosted on the same pooled element.
          const phase = phaseRef.current
          if ((error as { name?: unknown } | null)?.name !== 'NotAllowedError'
            || id !== playAttempt.current || video !== videoRef.current
            || source.kind !== 'ready' || phase.kind !== 'ready' || source.src !== phase.src
            || !video.paused || video.muted || userPausedRef.current) return
          rememberSoundRestriction(video)
          try {
            video.muted = true
          } catch {
            /* ignore */
          }
          // Flagged for gesture restoration: the first tap/keypress with the
          // fallback still in force brings sound back automatically.
          setAutoMuted(true)
          // The rejection can land long after the entry checks — and a
          // PageDown/scrollbar drag fires its first scroll event a frame
          // after the key, so no synchronous check can classify the gesture.
          // The muted start therefore ALWAYS defers through the guarded
          // resume path: the flush re-checks the latch and plays at the
          // gesture end (scrollend) or after the idle window when no scroll
          // follows. One deferral per fallback — a flushed start that fails
          // again stays down (see flushResumeRef).
          if (userPausedRef.current) return
          pendingResumeRef.current = true
          deferredStartRef.current = true
          if (scrollIdleRef.current === null) {
            scrollIdleRef.current = window.setTimeout(() => endGestureRef.current(), SCROLL_IDLE_MS)
          }
        })
      }
    } catch {
      /* play() threw synchronously — leave the native affordance */
    }
  }

  // Request audible playback while the opening gesture is still active.
  // Metadata may arrive well after WebKit has stopped accepting that gesture.
  const immersiveSrc = immersive && phase.kind === 'ready' ? phase.src : null
  useLayoutEffect(() => {
    const video = videoRef.current
    if (!immersiveSrc || !video || !video.paused || video.readyState >= 1
      || resumeRef.current || !navigator.userActivation?.isActive || (reels && reelsSound.muted)) return
    attemptImmersiveAutoplay(video)
  }, [immersiveSrc, videoUuid, reels])

  // Deferred starts flush at the END of a scroll gesture (scrollend, or a
  // scroll idle): the desired state is re-checked, so a user pause that
  // landed mid-drag still wins. Assigned per render, like stepDownRef.
  flushResumeRef.current = () => {
    if (!pendingResumeRef.current) return
    pendingResumeRef.current = false
    if (userPausedRef.current) return
    const video = videoRef.current
    if (video && !video.error && video.paused && !video.ended) {
      // A queued start from the muted fallback replays DIRECTLY: it already
      // failed once through attemptImmersiveAutoplay's unmuted attempt, and
      // re-entering the full fallback here would loop re-jections.
      if (deferredStartRef.current) {
        deferredStartRef.current = false
        try {
          const attempt = video.play()
          if (attempt && typeof attempt.catch === 'function') attempt.catch(() => {})
        } catch {
          /* leave the native affordance */
        }
        return
      }
      attemptImmersiveAutoplay(video)
    }
  }

  // The gesture-end routine, reachable from outside the scroll effect: the
  // muted fallback arms it when queueing a deferred start, so the flush also
  // happens when no scroll event ever opened the gesture.
  endGestureRef.current = () => {
    scrollGestureRef.current = false
    if (scrollIdleRef.current !== null) {
      window.clearTimeout(scrollIdleRef.current)
      scrollIdleRef.current = null
    }
    flushResumeRef.current()
  }

  // The scroll-gesture window: any scrolling anywhere (page, filmstrip,
  // panels — scroll does not bubble, so capture) opens it; `scrollend`
  // closes it where the browser supports the event, and SCROLL_IDLE_MS
  // without a scroll event closes it everywhere else.
  useEffect(() => {
    if (!immersive) return
    const endGesture = () => {
      scrollGestureRef.current = false
      if (scrollIdleRef.current !== null) {
        window.clearTimeout(scrollIdleRef.current)
        scrollIdleRef.current = null
      }
      flushResumeRef.current()
    }
    endGestureRef.current = endGesture
    const onScroll = () => {
      scrollGestureRef.current = true
      if (scrollIdleRef.current !== null) window.clearTimeout(scrollIdleRef.current)
      scrollIdleRef.current = window.setTimeout(endGesture, SCROLL_IDLE_MS)
    }
    document.addEventListener('scroll', onScroll, { capture: true, passive: true })
    document.addEventListener('scrollend', endGesture, { capture: true })
    return () => {
      document.removeEventListener('scroll', onScroll, { capture: true })
      document.removeEventListener('scrollend', endGesture, { capture: true })
      if (scrollIdleRef.current !== null) window.clearTimeout(scrollIdleRef.current)
      scrollGestureRef.current = false
      pendingResumeRef.current = false
    }
  }, [immersive])

  // Sound-by-default restoration: browsers that blocked the unmuted start
  // leave the clip muted, and nothing would ever unmute it again — every
  // scrolled-to dive would stay silent until the viewer finds the mute
  // button. The first user gesture (tap, click, keypress) with OUR fallback
  // still in force restores sound. A manual unmute via the transport clears
  // the flag through volumechange, so this never fights an intentional mute;
  // it only undoes what the fallback imposed. Playback is deliberately NOT
  // resumed here: a pointerdown/keydown can be the first half of a scroll
  // (PageDown, scrollbar grab) — playing before the scroll is observed would
  // fight the gesture — and resuming on a paused clip pre-empts the
  // transport, turning the viewer's Play click into a Pause. A stalled clip
  // waits for an explicit play, now with sound on; a programmatic pause
  // still auto-resumes through the gesture-end flush.
  useEffect(() => {
    if (!immersive || !autoMuted) return
    const video = soundRef.current || videoRef.current
    if (!video) return
    const restore = (event: Event) => {
      // The explicit sound toggle keeps its own semantics: it must toggle
      // to unmuted, not be pre-empted by an automatic unmute that its click
      // then flips back to muted. Every other first gesture (content taps,
      // Like, play/pause, keypresses) restores sound.
      // Touch activation arrives on release. Unmuting on touch down can
      // itself cause WebKit to pause the video.
      const target = event.target as HTMLElement | null
      // The gesture surface must first record that this tap is restoring
      // sound. A capture-phase unmute can re-render it before pointerdown.
      if (event.type === 'pointerdown' && ((event as PointerEvent).pointerType === 'touch'
        || target?.closest?.('.clip-gesture'))) return
      if (target?.closest?.('[data-sound-toggle]')) return
      const current = soundRef.current || videoRef.current
      // A viewer who muted Reels on purpose stays muted.
      if (reels && reelsSound.muted) {
        setAutoMuted(false)
        return
      }
      if (current && current.muted) {
        current.muted = false
        // Sound only — never start playback here (see the rationale above):
        // the restoring gesture can be the start of a scroll, and resuming a
        // paused clip pre-empts the transport's own play/pause toggle.
        setAutoMuted(false)
      }
      setAutoMuted(false)
    }
    const onVolume = () => {
      if (!(soundRef.current || videoRef.current)?.muted) setAutoMuted(false)
    }
    document.addEventListener('pointerdown', restore, true)
    document.addEventListener('pointerup', restore, true)
    document.addEventListener('keydown', restore, true)
    video.addEventListener('volumechange', onVolume)
    return () => {
      document.removeEventListener('pointerdown', restore, true)
      document.removeEventListener('pointerup', restore, true)
      document.removeEventListener('keydown', restore, true)
      video.removeEventListener('volumechange', onVolume)
    }
  }, [immersive, autoMuted, videoUuid, retryEpoch, videoEpoch])

  const handleLoadedMetadata = () => {
    const video = videoRef.current
    if (video) {
      if (video.videoHeight) onAspectRatioChange?.(video.videoWidth / video.videoHeight)
      video.playbackRate = playbackRate
      if (adoptedRef.current === video) {
        adoptedRef.current = null
        return
      }
      const resume = resumeRef.current
      if (resume) {
        resumeRef.current = null
        if (resume.time > 0 && Number.isFinite(video.duration)) {
          video.currentTime = Math.min(resume.time, Math.max(0, video.duration - 0.05))
        }
        if (!resume.playing) {
          // pause() also clears the element's autoplay intent.
          userPausedRef.current = true
          video.pause()
          return
        }
        if (!immersive) safePlay(video)
      }
      if (immersive) {
        attemptImmersiveAutoplay(soundRef.current || video)
        if (soundRef.current && soundRef.current !== video) void video.play().catch(() => {})
      }
    }
  }

  const handleCanPlay = () => {
    // A reloaded source is ready again, whether or not it resumes playing.
    setRecovering(false)
    const video = videoRef.current
    // Startup-only safety net for the case where loadedmetadata fired before
    // playback was possible. Never overrides an intentional pause: once the
    // clip has played or the viewer has paused, later canplay events (e.g.
    // after seeking) must not resume playback.
    if (
      video &&
      immersive &&
      video.paused &&
      !video.ended &&
      !hasPlayedRef.current &&
      !userPausedRef.current
    ) {
      attemptImmersiveAutoplay(video)
    }
  }

  const handlePlay = () => {
    playAttempt.current++
    hasPlayedRef.current = true
    playingIntentRef.current = true
    setRecovering(false)
  }

  const handlePause = () => {
    // A pause event alone is NOT the user's intent: programmatic pauses
    // (recoveries, source replacements, background swaps) fire it too, and
    // they must keep their auto-resume. Deliberate pauses latch through
    // reportUserPlaybackIntent instead, and the continuity paths re-assert
    // the latch for a pause carried across a source switch.
    const video = videoRef.current
    if (!video?.error && !resumeRef.current) playingIntentRef.current = false
  }

  /** Where the viewer is now, including a pending autoplay start. */
  const continuity = (): Continuity | null => {
    const video = videoRef.current
    if (!video) return resumeRef.current
    if (resumeRef.current && video.readyState < HTMLMediaElement.HAVE_METADATA) return resumeRef.current
    const starting = immersive && !hasPlayedRef.current && !userPausedRef.current
    return {
      time: video.currentTime || 0,
      playing: video.error ? playingIntentRef.current : !video.paused || starting,
    }
  }

  const handleDecodeError = () => {
    if (phase.kind !== 'ready') return
    const video = videoRef.current
    const code = video?.error?.code
    const presented = presentedSourceRef.current
    const wasPresenting = presented?.uuid === videoUuid && presented.src === phase.src
    // A copy on the phone that does not decode: stream the same file, same moment.
    if (video && playsLocalCopy(video)) {
      dropLocalCopy(phase.src)
      resumeRef.current = continuity()
      reloadMediaSource(video)
      return
    }
    if (isPlaylistUrl(phase.src)) {
      // A playing stream that lost its connection (or whose grants expired)
      // reloads in place with fresh playlists, a bounded number of times.
      if (video && wasPresenting && recoveriesRef.current < MAX_AUTO_RECOVERIES
        && (code === MEDIA_ERR_NETWORK || hlsEngineFailed(video))) {
        recoveriesRef.current += 1
        resumeRef.current = continuity()
        setRecovering(true)
        reloadMediaSource(video)
        return
      }
      // Otherwise playlists do not work here: continue on the clip's
      // progressive files (same choice, same moment), without an error card.
      hlsFailedRef.current = videoUuid
      if (autoStartRef.current === phase.src) autoStartRef.current = null
      releaseStatusGate()
      resumeRef.current = continuity()
      setRecovering(false)
      setPhase({ kind: 'checking' })
      retryStatusCheck()
      return
    }
    // The library hint was stale (the role route found no current Light):
    // fall back to the status-driven start silently, never an error card.
    if (!wasPresenting && phase.src === autoStartRef.current) {
      autoStartRef.current = null
      releaseStatusGate()
      resumeRef.current = continuity()
      setPhase({ kind: 'checking' })
      retryStatusCheck()
      return
    }
    // Playback routes redirect to short-lived grants: a dropped connection,
    // or a source that played and now refuses, usually needs a fresh grant.
    // Reload it in place, at the same moment, a bounded number of times.
    if (video && recoveriesRef.current < MAX_AUTO_RECOVERIES
      && (code === MEDIA_ERR_NETWORK || (wasPresenting && code === MEDIA_ERR_SRC_NOT_SUPPORTED))) {
      recoveriesRef.current += 1
      // A source that failed before its metadata still owes the earlier
      // moment (e.g. a quality switch): never overwrite it with 0.
      resumeRef.current = continuity()
      setRecovering(true)
      reloadMediaSource(video)
      retryStatusCheck()
      return
    }
    setRecovering(false)
    resumeRef.current = continuity()
    setDecodeError(true)
  }

  // Retry playback by re-checking status rather than reloading the same
  // source: the backend may now point at a different rendition, and B2
  // grants are short-lived presigned redirects. Never creates a new media
  // job; preparation authority stays with the backend status.
  const retryPlayback = () => {
    presentedSourceRef.current = null
    recoveriesRef.current = 0
    setDecodeError(false)
    // The decodeError flip reopens a fresh load generation. The src is
    // unchanged so nothing would reload on its own: flag a real element
    // restart, and the cover holds until the source re-presents.
    needsRestartRef.current = true
    retryStatusCheck()
  }

  // Explicit local preview → Light → HQ → Original; aliases are deduplicated.
  const originalSrc = phase.kind === 'ready' ? phase.originalSrc ?? null : null
  // Lite counts as the bottom step (like the proxy): Auto climbs from it.
  const qualityKeyOf = (url: string): QualityKey =>
    isHlsUrl(url) ? hlsLevel : roleOfUrl(url) ?? (url === hqSrc ? 'hq' : url === originalSrc ? 'original' : url === lightSrc ? 'light' : 'preview')
  const qualityLabels: Record<QualityKey, string> = {
    preview: t('videoPlayer.previewLabel'),
    light: t('videoPlayer.lightLabel'),
    hq: t('videoPlayer.hqLabel'),
    original: t('videoPlayer.originalQuality'),
  }
  const qualityOptions = phase.kind === 'ready'
    ? [...new Set([previewSrc, lightSrc, hqSrc, originalSrc].filter((url): url is string => !!url))]
        .map(url => ({ key: qualityKeyOf(url), url, label: qualityLabels[qualityKeyOf(url)] }))
    : []
  const currentQuality = phase.kind === 'ready' ? qualityKeyOf(phase.src) : 'preview'
  const reducedQuality = phase.kind === 'ready' && currentQuality !== 'original' && currentQuality !== 'hq' && phase.src !== hqSrc
  const lighterOption = phase.kind === 'ready' && qualityOptions[0]?.url !== phase.src ? qualityOptions[0] : undefined

  const autoQuality = immersive && choiceRef.current === null && getQualityPreference() === 'auto'
  const menuOptions = immersive && qualityOptions.length > 1
    ? [{ key: 'auto', label: `${t('videoPlayer.autoQuality')} · ${qualityLabels[currentQuality]}` }, ...qualityOptions]
    : qualityOptions

  /** Switch rendition where the viewer is: same moment, same play state. */
  const selectQuality = (key: string) => {
    if (key === 'auto') {
      steppedDown.current = false
      choiceRef.current = null
      setQualityPreference('auto')
      bumpPolicy()
      // Back to the adaptive stream where the clip has one.
      const adaptive = immersive && phase.kind === 'ready' && lightSrc && hlsFailedRef.current !== videoUuid
        ? autoHlsUrl(videoUuid, hlsModeRef.current, Boolean(liteSrc)) : null
      if (phase.kind === 'ready' && adaptive && !isHlsUrl(phase.src)) {
        cancelBackground()
        autoStartRef.current = null
        resumeRef.current = continuity()
        presentedSourceRef.current = null
        setDecodeError(false)
        setPhase({ ...phase, src: adaptive })
      }
      return
    }
    const option = qualityOptions.find(item => item.key === key)
    if (phase.kind !== 'ready' || !option) return
    cancelBackground()
    autoStartRef.current = null
    choiceRef.current = option.key
    if (immersive) setQualityPreference(option.key)
    bumpPolicy()
    resumeRef.current = continuity()
    presentedSourceRef.current = null
    setDecodeError(false)
    if (option.url === phase.src) {
      needsRestartRef.current = true
      setVideoEpoch(epoch => epoch + 1)
    } else {
      setPhase({ ...phase, src: option.url })
    }
  }

  // ---- Auto quality: network estimate, background HQ, stall step-down ----

  // Network estimate from real buffering: media seconds buffered per wall
  // second, times this rendition's bitrate. Near-instant fills (HTTP cache,
  // an element warmed before it was shown) are not network samples.
  useEffect(() => {
    const video = videoRef.current
    // The adaptive stream measures its own segments (hls.js) or none (native).
    if (!immersive || !gateKey || !video || isHlsUrl(gateKey) || localObjectUrl(gateKey)) return
    const key = qualityKeyOf(gateKey)
    const mbps = key === 'light' ? lightMbpsRef.current : key === 'preview' ? previewMbpsRef.current : NOMINAL_MBPS[key]
    return sampleBuffering(video, mbps)
  }, [immersive, gateKey, videoEpoch])
  // Which rendition the adaptive stream is showing: Light is 720 px on its
  // short side, HQ 1080 px. The quality menu reads "Auto · <rendition>".
  useEffect(() => {
    const video = videoRef.current
    if (!gateKey || !video || !isHlsUrl(gateKey)) return
    const onSize = () => {
      if (!video.videoWidth || !video.videoHeight) return
      // Short side: HQ ≥ 900 px, Lite (the metro rendition) ≤ 360 px.
      const side = Math.min(video.videoWidth, video.videoHeight)
      setHlsLevel(side >= 900 ? 'hq' : side <= 360 && liteSrc ? 'preview' : 'light')
    }
    onSize()
    video.addEventListener('resize', onSize)
    video.addEventListener('loadedmetadata', onSize)
    return () => {
      video.removeEventListener('resize', onSize)
      video.removeEventListener('loadedmetadata', onSize)
    }
  }, [gateKey, videoEpoch, liteSrc])
  // Same-origin media downloads (proxies) are measured exactly as they
  // finish; any new sample, from any source, re-evaluates this clip's Auto.
  useEffect(() => {
    if (!immersive) return
    observeMediaTransfers()
    return subscribeThroughput(bumpPolicy)
  }, [immersive, bumpPolicy])

  // Background upgrade (Auto only, with measured headroom): a second element
  // buffers the next rendition off-screen; it replaces the visible one only at a natural
  // boundary — when the viewer pauses (same frame, still paused) or when
  // the loop restarts — never mid-motion. Failures just keep the current
  // rendition.
  // Climb one step the network can sustain: proxy → Light, Light/proxy → HQ.
  const upgradeTarget = (() => {
    if (!(immersive && autoQuality && phase.kind === 'ready' && framePresented && !decodeError && !recovering)) return null
    // The adaptive stream switches renditions itself. A local copy is the
    // rendition chosen for this link, whole in memory: nothing to climb to
    // without a second download racing the next clips.
    if (isHlsUrl(phase.src) || steppedDown.current || localObjectUrl(phase.src)) return null
    const distinctHq = hqSrc && hqSrc !== lightSrc ? hqSrc : null
    if (currentQuality === 'light') return distinctHq && canAffordHq() ? distinctHq : null
    if (currentQuality !== 'preview') return null
    // With the proxy already fully downloaded, HQ need not compete
    // with playback. Skip the intermediate file and a second loop switch.
    const active = videoRef.current
    if (distinctHq && canAffordHq() && active && active.buffered.length === 1
      && active.buffered.start(0) < 0.05 && active.buffered.end(0) >= active.duration - 0.05) return distinctHq
    // While the proxy is still loading, keep the smaller upgrade first.
    if (lightSrc && lightSrc !== phase.src) return canAffordRate(lightMbpsRef.current) ? lightSrc : null
    return distinctHq && canAffordHq() ? distinctHq : null
  })()
  const backgroundTarget = decodeDown && phase.kind === 'ready' && decodeDown !== phase.src && framePresented
    && !decodeError && !recovering ? decodeDown : upgradeTarget
  useEffect(() => {
    const active = videoRef.current
    if (!backgroundTarget || !active || backgroundRef.current) return
    const target = backgroundTarget
    const next = document.createElement('video')
    next.muted = true
    next.playsInline = true
    next.preload = 'auto'
    next.loop = active.loop
    let ready = false
    let committing = false
    let adopted = false
    let lastTime = active.currentTime
    const timer = window.setTimeout(() => cancelBackground(), BACKGROUND_UPGRADE_TIMEOUT_MS)
    const commit = (playing: boolean) => {
      if (backgroundRef.current?.video !== next || !swapRef.current?.(next)) {
        committing = false
        return
      }
      // A user pause landing while the played swap was in flight (its play()
      // promise already resolving) must not adopt the element playing
      // behind the viewer's pause: the latch outranks the captured intent.
      if (playing && userPausedRef.current) {
        playing = false
        next.pause()
      }
      adopted = true
      adoptedRef.current = next
      backgroundRef.current = null
      detach()
      window.clearTimeout(timer)
      presentedSourceRef.current = { uuid: videoUuid, src: target }
      if (!playing) userPausedRef.current = true
      setGate({ key: target, presented: true })
      setPhase(prev => (prev.kind === 'ready' ? { ...prev, src: target } : prev))
    }
    const swapAt = (time: number, playing: boolean) => {
      if (committing || !ready) return
      committing = true
      const finish = () => {
        next.muted = active.muted
        next.volume = active.volume
        next.playbackRate = active.playbackRate
        if (!playing) {
          commit(false)
          return
        }
        // A user pause can land while the swap is seeking: the committing guard
        // above kept it from updating the captured intent, and the latch now
        // holds — the adopted element must be committed paused, not played
        // behind the viewer's pause.
        if (userPausedRef.current) {
          commit(false)
          return
        }
        try {
          const attempt = next.play()
          if (attempt && typeof attempt.then === 'function') {
            attempt.then(() => commit(true), () => cancelBackground())
          } else {
            commit(true)
          }
        } catch {
          cancelBackground()
        }
      }
      if (Math.abs(next.currentTime - time) < 0.01) finish()
      else {
        next.addEventListener('seeked', finish, { once: true })
        next.currentTime = time
      }
    }
    const onReady = () => {
      if (ready) return
      const buffered = next.buffered?.length ? next.buffered.end(next.buffered.length - 1) : 0
      const enough = next.readyState >= HTMLMediaElement.HAVE_ENOUGH_DATA
        || (next.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA && buffered >= Math.min(next.duration || Infinity, 4))
      if (!enough) return
      ready = true
      if (active.paused && !active.ended && !active.error) swapAt(active.currentTime, false)
    }
    const onPause = () => {
      if (!active.error && !active.ended) swapAt(active.currentTime, false)
    }
    const onTime = () => {
      const now = active.currentTime
      // The loop restarted: swap on the new lap, from its first frame.
      if (now + 0.25 < lastTime && !active.paused) swapAt(0, true)
      lastTime = now
    }
    const onError = () => cancelBackground()
    const detach = () => {
      next.removeEventListener('canplay', onReady)
      next.removeEventListener('canplaythrough', onReady)
      next.removeEventListener('progress', onReady)
      next.removeEventListener('error', onError)
      active.removeEventListener('pause', onPause)
      active.removeEventListener('timeupdate', onTime)
    }
    next.addEventListener('canplay', onReady)
    next.addEventListener('canplaythrough', onReady)
    next.addEventListener('progress', onReady)
    next.addEventListener('error', onError)
    active.addEventListener('pause', onPause)
    active.addEventListener('timeupdate', onTime)
    backgroundRef.current = {
      video: next,
      dispose: () => {
        detach()
        window.clearTimeout(timer)
        if (!adopted) releaseDetached(next)
      },
    }
    next.src = target
    return () => {
      if (backgroundRef.current?.video === next) cancelBackground()
    }
  }, [backgroundTarget, videoEpoch, videoUuid, cancelBackground])

  // Auto steps down one rendition after repeated or long stalls, at the
  // same moment and play state (continuity), and lowers the estimate so it
  // does not climb straight back.
  const stepDownRef = useRef<(reason?: 'decode') => void>(() => {})
  stepDownRef.current = (reason) => {
    // A local copy never waits on the network; stepping down would reload a
    // remote file in its place.
    if (!autoQuality || phase.kind !== 'ready' || localObjectUrl(phase.src)) return
    const adaptive = isHlsUrl(phase.src)
    // Give adaptive playback its own recovery window before leaving the
    // stream. Only a separate lighter file (Lite, else the proxy) can rescue
    // a stalled master.
    // A small source's Lite IS its Light: then the proxy is the lighter file.
    const distinctLite = liteSrc && liteSrc !== lightSrc && liteSrc !== hqSrc ? liteSrc : null
    const lower = adaptive ? distinctLite ?? previewSrc
      : currentQuality === 'hq' || currentQuality === 'original' ? lightSrc ?? previewSrc
      : currentQuality === 'light' ? distinctLite ?? previewSrc
      // The proxy (a seeded start) stalling on a weak link: Lite is lighter.
      : phase.src === previewSrc ? distinctLite : null
    if (!lower || lower === phase.src || (adaptive && (lower === lightSrc || lower === hqSrc))) return
    // Already preparing that lighter file: let it finish.
    if (reason === 'decode' && !adaptive && decodeDown === lower) return
    if (adaptive) hlsFailedRef.current = videoUuid
    steppedDown.current = true
    if (reason === 'decode' && !adaptive) {
      // Frames drop but the clip still plays: a reload here would freeze and
      // jump it. Prepare the lighter file and swap at a natural boundary.
      cancelBackground()
      setDecodeDown(lower)
      return
    }
    if (reason !== 'decode') recordUnderrun(currentQuality === 'light' ? lightMbpsRef.current : NOMINAL_MBPS[currentQuality])
    cancelBackground()
    autoStartRef.current = null
    resumeRef.current = continuity()
    presentedSourceRef.current = null
    setPhase({ ...phase, src: lower })
  }
  useEffect(() => {
    const video = videoRef.current
    if (!immersive || !gateKey || !video) return
    const stopWatching = isHlsUrl(gateKey) ? undefined : watchFrameDrops(video, () => {
      if (presentedSourceRef.current?.src === gateKey) stepDownRef.current('decode')
    })
    const stalls: number[] = []
    let timer: number | undefined
    const cancel = () => {
      window.clearTimeout(timer)
      timer = undefined
    }
    const onWaiting = () => {
      if (timer !== undefined || video.paused || video.seeking || presentedSourceRef.current?.src !== gateKey) return
      const position = video.currentTime
      timer = window.setTimeout(() => {
        cancel()
        if (!video.paused && !video.seeking && !document.hidden && video.currentTime === position
          && presentedSourceRef.current?.src === gateKey) stepDownRef.current()
      }, isHlsUrl(gateKey) ? 2 * LONG_STALL_MS : LONG_STALL_MS)
    }
    const onPlaying = () => {
      if (timer === undefined) return
      cancel()
      if (isHlsUrl(gateKey)) return
      const now = performance.now()
      while (stalls.length && now - stalls[0] > STALL_WINDOW_MS) stalls.shift()
      stalls.push(now)
      if (stalls.length >= 2) stepDownRef.current()
    }
    video.addEventListener('waiting', onWaiting)
    video.addEventListener('playing', onPlaying)
    video.addEventListener('pause', cancel)
    video.addEventListener('seeking', cancel)
    return () => {
      cancel()
      stopWatching?.()
      video.removeEventListener('waiting', onWaiting)
      video.removeEventListener('playing', onPlaying)
      video.removeEventListener('pause', cancel)
      video.removeEventListener('seeking', cancel)
    }
  }, [immersive, gateKey, videoEpoch])

  const canPrepareProxy = Boolean(originalSrc && canRequest && (!previewSrc || previewSrc === originalSrc))
  const qualityControl = phase.kind === 'ready' && !decodeError && (qualityOptions.length > 1 || reducedQuality || canPrepareProxy)
    ? <div className={immersive ? 'clip-player-chip clip-quality' : 'clip-player-chip clip-quality is-embedded'}>
        {canPrepareProxy && <button type="button" className="clip-quality-pill" onClick={requestMedia} disabled={isRequesting}>{isRequesting ? t('videoPlayer.requesting') : prepareFailed ? t('videoPlayer.prepareClipRetry') : t('videoPlayer.prepareClip')}</button>}
        <QualityMenu options={menuOptions} current={autoQuality && menuOptions[0]?.key === 'auto' ? 'auto' : currentQuality} reduced={reducedQuality} onSelect={selectQuality} />
      </div>
    : null

  const stateLabel = (state: string) =>
    PREPARATION_STATE_KEYS.includes(state)
      ? t(`videoPlayer.states.${state}`)
      : preparationLabel(state)

  const preparing = phase.kind === 'preparing' ? phase : null
  const preparingText = preparing
    ? preparing.stopped
      ? t('videoPlayer.statusChecksStopped', { state: stateLabel(preparing.state) })
      : stale
        ? t('videoPlayer.connectionInterrupted', { state: stateLabel(preparing.state) })
        : preparing.longRunning
          ? t('videoPlayer.stillPreparing')
          : t('videoPlayer.preparingMedia', { state: stateLabel(preparing.state) })
    : null

  // The incoming-clip cover holds from the first paint — including a poster-
  // only seed whose status lookup is still checking and an in-flight
  // preparation — until the current source presents its first frame. Decode
  // failures hand over to the load-failed state instead.
  const coverHeld =
    immersive &&
    !decodeError &&
    !framePresented &&
    (phase.kind === 'checking' || phase.kind === 'preparing' || phase.kind === 'ready')

  // The immersive loading layer; after SLOW_LOAD_MS it says so and offers a retry
  // instead of spinning forever on a weak connection.
  const loadingShown = immersive && !decodeError && (phase.kind === 'checking' || (phase.kind === 'ready' && (!framePresented || recovering)))
  const [slowLoad, setSlowLoad] = useState(false)
  useEffect(() => {
    setSlowLoad(false)
    if (!loadingShown) return
    const timer = setTimeout(() => setSlowLoad(true), SLOW_LOAD_MS)
    return () => clearTimeout(timer)
  }, [loadingShown, videoEpoch, retryEpoch])

  return (
    <div className="relative isolate h-full w-full overflow-hidden bg-black">
      {/* Unauthenticated: session expired or never set — prompt to sign in. */}
      {!authChecking && !user && (
        <div className="absolute inset-0 z-30 flex flex-col items-center justify-center bg-black/80 px-6">
          <div className="max-w-sm text-center">
            <LogIn className="mx-auto mb-3 h-10 w-10 text-app-accent" />
            <p className="mb-2 font-semibold text-app-text">{t('videoPlayer.signInToPlay')}</p>
            <p className="mb-4 text-sm text-app-muted">{t('videoPlayer.sessionExpired')}</p>
            <Link
              to="/login"
              state={{ from: window.location.pathname }}
              className="inline-flex items-center gap-2 rounded-lg border border-app-accent bg-app-panel px-4 py-2 font-semibold text-app-accent transition hover:bg-app-panel-elevated"
            >
              <LogIn className="h-4 w-4" />
              {t('videoPlayer.signIn')}
            </Link>
          </div>
        </div>
      )}

      {/* Native controls remain available in embedded analysis views. */}
      {immersive ? <PreparedVideo
        videoUuid={videoUuid}
        originalSrc={phase.kind === 'ready' ? phase.originalSrc || undefined : undefined}
        onVideoChange={handleVideoChange}
        swapRef={swapRef}
        warmupDone={warmupDone}
        videoRef={videoRef}
        soundRef={soundRef}
        className="block h-full w-full bg-black clip-video"
        src={phase.kind === 'ready' ? phase.src : undefined}
        poster={posterSrc || undefined}
        label={t('videoPlayer.videoAria', { code: diveCode, height })}
        onLoadedMetadata={handleLoadedMetadata}
        onCanPlay={handleCanPlay}
        onPlay={handlePlay}
        onPause={handlePause}
        onError={handleDecodeError}
      /> : (
      <video
        ref={videoRef}
        className={`block h-full w-full bg-black ${immersive ? "clip-video" : "object-contain"}`}
        src={phase.kind === 'ready' ? phase.src : undefined}
        controls={!immersive}
        autoPlay={immersive}
        loop={immersive}
        playsInline
        onLoadedMetadata={handleLoadedMetadata}
        onCanPlay={handleCanPlay}
        onPlay={handlePlay}
        onPause={handlePause}
        onError={handleDecodeError}
        preload={immersive ? 'auto' : 'metadata'}
        poster={posterSrc || undefined}
        aria-label={t('videoPlayer.videoAria', { code: diveCode, height })}
      />
      )}

      {/* Incoming-clip cover: the cached poster held above the video from
          the first paint until THIS source presents its first frame — the
          same poster bytes and full-bleed cover crop the pager neighbor
          frames show, so opening and swiping hand off without a black gap.
          Missing or failed posters get an honest non-black placeholder. */}
      {coverHeld && (
        <div className="clip-cover" aria-hidden="true" data-testid="clip-cover">
          {posterSrc && !posterFailed ? (
            <img
              src={posterSrc}
              alt=""
              draggable={false}
              onError={() => setPosterFailed(true)}
            />
          ) : (
            <div className="clip-cover-empty" />
          )}
        </div>
      )}

      {immersive && phase.kind === 'ready' && !decodeError && <ImmersiveControls key={videoEpoch} autoMuted={autoMuted} videoRef={videoRef} soundRef={soundRef} playbackRate={playbackRate} onPlaybackRateChange={onPlaybackRateChange} mediaPresented={framePresented} waitCovered={recovering} onLike={onLike} onNavigate={onNavigate} dragEnabled={dragEnabled} onDragUpdate={onDragUpdate} onDragEnd={onDragEnd} onPinchStart={onPinchStart} onPinchUpdate={onPinchUpdate} onPinchEnd={onPinchEnd} onTapAt={onTapAt} onHudPauseChange={onHudPauseChange} onHudPressChange={onHudPressChange} reels={reels} autoScroll={autoScroll} sheetMuteSlot={sheetMuteSlot} onUserSeek={onUserSeek} onUserTap={() => { playAttempt.current++ }} onUserPlayIntent={() => reportUserPlaybackIntent('play')} onUserPauseIntent={() => reportUserPlaybackIntent('pause')} />}

      {/* Failed initial status lookup that did NOT end playback (a seeded
          warm clip): a separate, non-covering status check affordance. */}
      {statusUnknown && phase.kind === 'ready' && !decodeError && (
        <div
          className="absolute inset-x-4 bottom-24 z-20 flex items-center justify-center gap-3 rounded-lg bg-black/60 px-3 py-2"
          role="alert"
        >
          <WifiOff className="hidden h-4 w-4 text-app-muted sm:inline" />
          <p className="text-xs text-app-text">{t('videoPlayer.statusCheckFailed')}</p>
          <button
            type="button"
            onClick={retryStatusCheck}
            className="touch-target inline-flex items-center gap-2 rounded-lg border border-app-accent bg-app-panel px-3 py-1 text-xs font-semibold text-app-accent"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            {t('videoPlayer.retryStatusCheck')}
          </button>
        </div>
      )}

      {phase.kind === 'ready' && !decodeError && (
        <p className="sr-only" role="status">
          {t('videoPlayer.mediaReady')}
        </p>
      )}

      {/* Immersive viewer: one calm loading layer, from the status lookup until
          the first frame, shown only if loading is not instant. */}
      {loadingShown && (
        <div className="clip-loading" role="status">
          <span className="clip-loading-ring" aria-hidden="true" />
          <p>{slowLoad ? t('videoPlayer.slowLoading') : t('videoPlayer.loadingVideo')}</p>
          {slowLoad && (
            <button type="button" className="clip-loading-retry" onClick={retryPlayback}>
              {t('videoPlayer.tryAgain')}
            </button>
          )}
        </div>
      )}

      {/* Initial status lookup in progress. */}
      {!immersive && phase.kind === 'checking' && (
        <div
          className="absolute inset-0 z-20 flex flex-col items-center justify-center bg-black/60"
          role="status"
        >
          <div className="ops-running-icon h-10 w-10 rounded-full border-4 border-app-accent border-t-transparent"></div>
          <p className="mt-3 text-sm text-app-text">{t('videoPlayer.checking')}</p>
          {lastPreparingStateRef.current && (
            <p className="mt-1 text-xs text-app-muted">
              {t('videoPlayer.lastKnownState', { state: stateLabel(lastPreparingStateRef.current) })}
            </p>
          )}
        </div>
      )}

      {/* Active preparation, in user terms: three steps and one action. */}
      {immersive && preparing && (() => {
        const step = PREPARATION_STEPS.findIndex(states => states.includes(preparing.state))
        const title = preparing.stopped ? t('videoPlayer.preparingPaused') : stale ? t('videoPlayer.connectionLost') : t('videoPlayer.preparingTitle')
        const hint = preparing.stopped || stale ? t('videoPlayer.tryAgainHint') : preparing.longRunning ? t('videoPlayer.preparingSlow') : t('videoPlayer.preparingHint')
        return <div className="clip-state" role={preparing.stopped ? 'alert' : 'status'}>
          <div className="clip-state-card">
            <Video aria-hidden="true" size={26} />
            <p className="clip-state-title">{title}</p>
            <p className="clip-state-hint">{hint}</p>
            {!preparing.stopped && !stale && <ol className="clip-state-steps">
              {(['retrieve', 'convert', 'send'] as const).map((key, index) => <li key={key} className={index < step ? 'is-done' : index === step ? 'is-now' : undefined}>{t(`videoPlayer.steps.${key}`)}</li>)}
            </ol>}
            {(preparing.stopped || stale || preparing.longRunning) && <button type="button" className="clip-state-action" onClick={retryStatusCheck}><RefreshCw size={16} aria-hidden="true" />{t('videoPlayer.retry')}</button>}
          </div>
        </div>
      })()}

      {/* Active preparation: named backend states, honest connectivity. */}
      {!immersive && preparing && (
        <div className="absolute inset-0 z-20 flex flex-col items-center justify-center bg-black/60">
          {!preparing.stopped && (
            <div className="ops-running-icon h-10 w-10 rounded-full border-4 border-app-accent border-t-transparent"></div>
          )}
          <div
            className="absolute inset-x-4 bottom-6 text-center"
            role={preparing.stopped ? 'alert' : 'status'}
          >
            <p className="text-sm text-app-text">{preparingText}</p>
            {(preparing.stopped || preparing.longRunning) && (
              <button
                type="button"
                onClick={retryStatusCheck}
                className="touch-target mt-3 inline-flex items-center gap-2 rounded-lg border border-app-accent bg-app-panel px-4 py-2 font-semibold text-app-accent transition hover:bg-app-panel-elevated"
              >
                <RefreshCw className="h-4 w-4" />
                {preparing.stopped ? t('videoPlayer.checkStatusAgain') : t('videoPlayer.checkStatusNow')}
              </button>
            )}
          </div>
        </div>
      )}

      {/* Reels: a clip that cannot play still swipes to its neighbors. */}
      {immersive && reels && !(phase.kind === 'ready' && !decodeError) && (
        <ImmersiveControls videoRef={stillRef} playbackRate={playbackRate} mediaPresented={false} gestureOnly onNavigate={onNavigate} dragEnabled={dragEnabled} onDragUpdate={onDragUpdate} onDragEnd={onDragEnd} />
      )}
      {immersive && (phase.kind === 'transport-failed' || phase.kind === 'prepare-failed' || (phase.kind === 'ready' && decodeError)) && (
        <div className="clip-state" role="alert">
          <div className="clip-state-card">
            {phase.kind === 'transport-failed' ? <WifiOff aria-hidden="true" size={26} /> : <Video aria-hidden="true" size={26} />}
            <p className="clip-state-title">{phase.kind === 'transport-failed' ? t('videoPlayer.unreachableTitle') : t('videoPlayer.unavailableTitle')}</p>
            <p className="clip-state-hint">{phase.kind === 'transport-failed' ? t('videoPlayer.unreachableHint') : phase.kind === 'prepare-failed' && canRequest ? t('videoPlayer.unavailablePrepareHint') : t('videoPlayer.unavailableHint')}</p>
            {phase.kind === 'transport-failed' && <button type="button" className="clip-state-action" onClick={retryStatusCheck}><RefreshCw size={16} aria-hidden="true" />{t('videoPlayer.retry')}</button>}
            {phase.kind === 'prepare-failed' && canRequest && <button type="button" className="clip-state-action" onClick={requestMedia} disabled={isRequesting}><DownloadCloud size={16} aria-hidden="true" />{isRequesting ? t('videoPlayer.requesting') : t('videoPlayer.prepareAgain')}</button>}
            {phase.kind === 'ready' && decodeError && <button type="button" className="clip-state-action" onClick={retryPlayback}><RefreshCw size={16} aria-hidden="true" />{t('videoPlayer.retry')}</button>}
            {phase.kind === 'ready' && decodeError && lighterOption && <button type="button" className="clip-state-action is-quiet" onClick={() => selectQuality(lighterOption.key)}>{t('videoPlayer.usePreview')}</button>}
          </div>
        </div>
      )}

      {/* Terminal transport failure of the initial status lookup. */}
      {!immersive && phase.kind === 'transport-failed' && (
        <div
          className="absolute inset-0 z-30 flex flex-col items-center justify-center bg-black/80"
          role="alert"
        >
          <div className="max-w-sm px-6 text-center">
            <WifiOff className="mx-auto mb-3 h-10 w-10 text-app-muted" />
            <p className="mb-4 font-semibold text-app-text">
              {t('videoPlayer.statusCheckFailed')}
            </p>
            <button
              type="button"
              onClick={retryStatusCheck}
              className="touch-target inline-flex items-center gap-2 rounded-lg border border-app-accent bg-app-panel px-4 py-2 font-semibold text-app-accent transition hover:bg-app-panel-elevated"
            >
              <RefreshCw className="h-4 w-4" />
              {t('videoPlayer.retryStatusCheck')}
            </button>
          </div>
        </div>
      )}

      {/* Backend-reported preparation failure, or a failed prepare request. */}
      {!immersive && phase.kind === 'prepare-failed' && (
        <div
          className="absolute inset-0 z-30 flex flex-col items-center justify-center bg-black/80"
          role="alert"
        >
          <div className="max-w-sm px-6 text-center">
            <p className="mb-2 text-app-text">{t('videoPlayer.noVideo')}</p>
            <p className="mb-4 text-sm text-app-muted">{phase.message || t(`videoPlayer.${phase.fallback}`)}</p>
            {canRequest && (
              <button
                type="button"
                onClick={requestMedia}
                disabled={isRequesting}
                className="touch-target inline-flex items-center gap-2 rounded-lg border border-app-accent bg-app-panel px-4 py-2 font-semibold text-app-accent transition hover:bg-app-panel-elevated disabled:cursor-not-allowed disabled:opacity-60"
              >
                <DownloadCloud className="h-4 w-4" />
                {isRequesting ? t('videoPlayer.requesting') : t('videoPlayer.retryPrepare')}
              </button>
            )}
          </div>
        </div>
      )}

      {reels ? (qualitySlot && qualityControl ? createPortal(qualityControl, qualitySlot) : null) : qualityControl}
      {/* Video decode/load failure of an otherwise ready clip. */}
      {!immersive && phase.kind === 'ready' && decodeError && (
        <div
          className="absolute inset-0 z-30 flex flex-col items-center justify-center bg-black/80"
          role="alert"
        >
          <div className="max-w-sm px-6 text-center">
            <p className="mb-4 font-semibold text-app-text">
              {t('videoPlayer.loadFailed')}
            </p>
            <button
              type="button"
              onClick={retryPlayback}
              className="touch-target inline-flex items-center gap-2 rounded-lg border border-app-accent bg-app-panel px-4 py-2 font-semibold text-app-accent transition hover:bg-app-panel-elevated"
            >
              <RefreshCw className="h-4 w-4" />
              {t('videoPlayer.tryAgain')}
            </button>
            {lighterOption && <button type="button" className="touch-target mt-3 block w-full rounded-lg border border-app px-4 py-2 text-app-text" onClick={() => selectQuality(lighterOption.key)}>{t('videoPlayer.usePreview')}</button>}
            {!lighterOption && canRequest && (
              <button
                type="button"
                onClick={requestMedia}
                disabled={isRequesting}
                className="touch-target mt-3 inline-flex w-full items-center justify-center gap-2 rounded-lg border border-app-accent bg-app-panel px-4 py-2 font-semibold text-app-accent transition hover:bg-app-panel-elevated disabled:cursor-not-allowed disabled:opacity-60"
              >
                <DownloadCloud className="h-4 w-4" />
                {isRequesting ? t('videoPlayer.requesting') : t('videoPlayer.prepareClip')}
              </button>
            )}
          </div>
        </div>
      )}

      {/* Clip exists but no rendition is prepared yet — explicit action. */}
      {phase.kind === 'not-cached' && canRequest && (
        <div
          className="pointer-events-none absolute inset-0 z-30 flex flex-col items-center justify-center bg-black/80 px-6"
          role="status"
        >
          {/* Only the card's buttons take taps: a swipe anywhere else, the
              card's text included, still pages the feed. */}
          <div className="max-w-sm text-center [&_button]:pointer-events-auto">
            <Clock className="mx-auto mb-3 h-10 w-10 text-app-accent" />
            <p className="mb-4 font-semibold text-app-text">
              {t('videoPlayer.notCached')}
            </p>
            <button
              type="button"
              onClick={requestMedia}
              disabled={isRequesting}
              className="touch-target inline-flex items-center gap-2 rounded-lg border border-app-accent bg-app-panel px-4 py-2 font-semibold text-app-accent transition hover:bg-app-panel-elevated disabled:cursor-not-allowed disabled:opacity-60"
            >
              <DownloadCloud className="h-4 w-4" />
              {isRequesting ? t('videoPlayer.requesting') : t('videoPlayer.prepareClip')}
            </button>
          </div>
        </div>
      )}

      {/* Media exists but cannot be requested right now — say so honestly. */}
      {phase.kind === 'not-cached' && !canRequest && (
        <div
          className="pointer-events-none absolute inset-0 z-10 flex flex-col items-center justify-center bg-black/80 pl-5 pr-20 sm:px-6"
          role="status"
        >
          <p className="max-w-xs text-center text-sm text-app-muted sm:max-w-sm">
            {t('videoPlayer.noPlayable')}
          </p>
        </div>
      )}
    </div>
  )
}

export default DiveVideoPlayer
