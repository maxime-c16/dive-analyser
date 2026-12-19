import React, { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Sparkles, WifiOff } from 'lucide-react'
import { useAuth } from '../contexts/AuthContext'
import { loadChunk } from '../utils/chunkLoad'
import { clearLibraryCache } from '../services/libraryCache'
import { FeedError, getFeedPage, saveFeedChoice, type FeedEventKind, type FeedItem } from '../services/reelsFeedApi'
import { createFeedEvents, type FeedEvents } from '../services/reelsFeedEvents'
import { createWatchTracker, type WatchTracker } from '../utils/reelsWatch'
import type { Attempt } from '../utils/attemptPresentation'
import type { ClipFeed } from '../components/clip-viewer/ClipViewer'
import { MINE_LIBRARY, MINE_STATE, mineClip, mineClipUrl, playerExitSteps, rememberPlayerTab, switchedFeedState, tabSlide, type PlayerTab } from '../utils/playerTabs'
import { PlayerShell } from '../components/clip-viewer/PlayerFeedTabs'

const ClipViewer = lazy(() => loadChunk(() => import('../components/clip-viewer/ClipViewer')))

/** Fetch the next page once the viewer is this close to the end of what is loaded. */
export const FEED_PREFETCH_REMAINING = 2
const MAX_EMPTY_PAGES = 3
/** How long a hide or "more like this" confirmation stays up. */
const NOTICE_MS = 6_000

type Choice = { item: FeedItem; position: number; kind: 'hide' | 'undo_hide' | 'more'; version?: number }
type Notice = { choice: Choice; state: 'pending' | 'saved' | 'failed' | 'expired' }

/** Each account gets its own feed state: nothing carries over a switch. */
export default function ForYou() {
  const { user } = useAuth()
  const feedAccount = useRef<number | null>(null)
  feedAccount.current = user?.user_id ?? null
  if (!user) return null
  return <ForYouFeed key={user.user_id} feedAccount={feedAccount} account={user.user_id} />
}

type Load = 'loading' | 'ready' | 'error' | 'unavailable'

/** The feed as it was when "Mes plongeons" opened: coming back resumes it
 * (same visit, same clips, same place) instead of starting a new one. */
type Kept = { account: number; items: FeedItem[]; selectedId: number | null; cursor: string | null; at: number }
let kept: Kept | null = null
const KEPT_MS = 30 * 60_000

/** Appends a page's new clips; a clip already in the feed keeps its place and impression. */
export function appendFeedItems(current: FeedItem[], incoming: FeedItem[]): FeedItem[] {
  const known = new Set(current.map(item => item.attempt.id))
  const added = incoming.filter(item => {
    if (known.has(item.attempt.id)) return false
    known.add(item.attempt.id)
    return true
  })
  return added.length ? [...current, ...added] : current
}

function ForYouFeed({ account, feedAccount }: { account: number; feedAccount: React.RefObject<number> }) {
  const { t } = useTranslation()
  const { refresh } = useAuth()
  // An auth recheck can replace this function without changing accounts.
  // Only a new account or an explicit retry should start a fresh visit.
  const refreshRef = useRef(refresh)
  refreshRef.current = refresh
  const navigate = useNavigate()
  const location = useLocation()
  const [resume] = useState(() => {
    const back = (location.state as { tab?: string } | null)?.tab === 'forYou'
    return back && kept && kept.account === account && Date.now() - kept.at < KEPT_MS ? kept : null
  })
  // Spent once this feed is up; cleared after mount so a repeated render still finds it.
  useEffect(() => { kept = null }, [])
  const [items, setItems] = useState<FeedItem[]>(() => resume?.items ?? [])
  const [selectedId, setSelectedId] = useState<number | null>(() => resume?.selectedId ?? null)
  const [cursor, setCursor] = useState<string | null>(() => resume?.cursor ?? null)
  const [load, setLoad] = useState<Load>(() => (resume ? 'ready' : 'loading'))
  const [loadingMore, setLoadingMore] = useState(false)
  const [moreFailed, setMoreFailed] = useState(false)
  const [emptyPages, setEmptyPages] = useState(0)
  const [online, setOnline] = useState(() => typeof navigator === 'undefined' || navigator.onLine !== false)
  const [more, setMore] = useState<ReadonlySet<string>>(() => new Set())
  const [notice, setNotice] = useState<Notice | null>(null)
  const [undoChoice, setUndoChoice] = useState<Choice | null>(null)
  const [emptyUndoButton, setEmptyUndoButton] = useState<HTMLButtonElement | null>(null)
  const saving = useRef(false)
  const hideVersions = useRef(new Map<string, number>())
  const [playbackRate, setPlaybackRate] = useState(1)
  const [reloadKey, setReloadKey] = useState(0)
  const seenAnyRef = useRef(false)
  if (items.length) seenAnyRef.current = true

  // One outcome log per mount: leaving the feed sends what is left, unless
  // the account changed meanwhile (those IDs would be another member's).
  const eventsRef = useRef<FeedEvents | null>(null)
  useEffect(() => {
    const queue = createFeedEvents()
    eventsRef.current = queue
    return () => {
      queue.close(feedAccount.current === account)
      if (eventsRef.current === queue) eventsRef.current = null
    }
  }, [account, feedAccount])
  const record = useCallback((impression: string, kind: FeedEventKind) => {
    eventsRef.current?.record(impression, kind)
  }, [])
  const abortRef = useRef<AbortController | null>(null)

  const fetchPage = useCallback(async (from: string | null, first: boolean) => {
    // One page at a time; the first page replaces any request in flight.
    if (abortRef.current && !first) return
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller
    if (!first) {
      setLoadingMore(true)
      setMoreFailed(false)
    }
    try {
      // The watch effect records the departing clip before the paging effect.
      // Give that feedback a chance to reach the ranker even on quick swipes.
      const queue = eventsRef.current
      if (!first && queue?.pending()) {
        let timeout: ReturnType<typeof setTimeout> | undefined
        try {
          await Promise.race([
            queue.flush(),
            new Promise<void>(resolve => { timeout = setTimeout(resolve, 300) }),
          ])
        } finally {
          clearTimeout(timeout)
        }
        if (controller.signal.aborted) return
      }
      let page
      try {
        page = await getFeedPage(from, controller.signal)
      } catch (error) {
        // An expired visit (two hours): a new visit continues the same feed.
        if (!(error instanceof FeedError && error.expired && from)) throw error
        page = await getFeedPage(null, controller.signal)
      }
      if (controller.signal.aborted) return
      setItems(current => appendFeedItems(current, page.items))
      setEmptyPages(count => page.items.length || !page.next_cursor ? 0 : count + 1)
      setCursor(page.next_cursor)
      if (first) setLoad('ready')
    } catch (error) {
      if (controller.signal.aborted || (error as Error)?.name === 'AbortError') return
      const failure = error instanceof FeedError ? error : new FeedError(0)
      if (failure.status === 401) void refreshRef.current()
      if (first) setLoad(failure.forbidden ? 'unavailable' : 'error')
      else if (failure.forbidden) setLoad('unavailable')
      else setMoreFailed(true)
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null
        if (!first) setLoadingMore(false)
      }
    }
  }, [])

  useEffect(() => {
    // A resumed feed is already here; only a retry starts a new visit.
    if (resume && reloadKey === 0) return
    setLoad('loading')
    void fetchPage(null, true)
    return () => {
      abortRef.current?.abort()
      abortRef.current = null
    }
  }, [fetchPage, reloadKey, resume])

  // Offline: playback of clips already here continues; requests resume on reconnect.
  useEffect(() => {
    const goOnline = () => {
      setOnline(true)
      void eventsRef.current?.flush()
    }
    const goOffline = () => setOnline(false)
    const leaving = () => { void eventsRef.current?.flush(true) }
    const hidden = () => {
      if (document.visibilityState === 'hidden') leaving()
    }
    window.addEventListener('online', goOnline)
    window.addEventListener('offline', goOffline)
    document.addEventListener('visibilitychange', hidden)
    window.addEventListener('pagehide', leaving)
    return () => {
      window.removeEventListener('online', goOnline)
      window.removeEventListener('offline', goOffline)
      document.removeEventListener('visibilitychange', hidden)
      window.removeEventListener('pagehide', leaving)
    }
  }, [])

  const index = useMemo(() => {
    if (!items.length) return -1
    const found = items.findIndex(item => item.attempt.id === selectedId)
    return found >= 0 ? found : 0
  }, [items, selectedId])
  const current = index >= 0 ? items[index] : null
  const selection = useRef({ current, items, index })
  selection.current = { current, items, index }
  // Stable between renders: the viewer's preload and warm windows follow it.
  const attempts = useMemo(() => items.map(item => item.attempt), [items])

  // A failed page is retried by itself once the connection is back.
  useEffect(() => {
    if (online && moreFailed) setMoreFailed(false)
  }, [online]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (notice?.state !== 'saved') return
    const timer = setTimeout(() => setNotice(null), NOTICE_MS)
    return () => clearTimeout(timer)
  }, [notice])

  // --- Exposure and feedback for the clip on screen --------------------------
  const watchRef = useRef<{ impression: string; attemptId: number; position: number; tracker: WatchTracker } | null>(null)
  const videoRef = useRef<{ attemptId: number; video: HTMLVideoElement | null }>({ attemptId: -1, video: null })
  const coveredRef = useRef(false)
  const hidingRef = useRef<string | null>(null)
  const viewedRef = useRef(new Set<string>())

  useEffect(() => {
    if (!current) return
    const impression = current.impression_id
    const previous = watchRef.current
    if (previous?.impression === impression) {
      previous.position = index
      return
    }
    if (previous) {
      // Only a quick departure from a playing clip is a skip. Going
      // back, a hide, auto-scroll at the end, or a clip that never started
      // (a playback issue) is not.
      const forward = index > previous.position || !items.some(item => item.impression_id === previous.impression)
      if (forward && previous.tracker.earlyExit && hidingRef.current !== previous.impression) {
        record(previous.impression, 'skip')
      }
      previous.tracker.dispose()
    }
    hidingRef.current = null
    const returning = viewedRef.current.has(impression)
    const tracker = createWatchTracker({
      onView: () => {
        record(impression, 'view')
        viewedRef.current.add(impression)
        // Coming back to a clip already watched in this visit is a deliberate replay.
        if (returning) record(impression, 'replay')
      },
      onComplete: () => record(impression, 'complete'),
      onReplay: () => record(impression, 'replay'),
    })
    tracker.setCovered(coveredRef.current)
    if (videoRef.current.attemptId === current.attempt.id) tracker.attach(videoRef.current.video)
    watchRef.current = { impression, attemptId: current.attempt.id, position: index, tracker }
  }, [current, index, items, record])

  useEffect(() => () => {
    watchRef.current?.tracker.dispose()
    watchRef.current = null
  }, [])

  // Very sparse catalogs can have long runs without playable clips. Keep the
  // cursor, but wait for an explicit action before another burst of requests.
  const scanPaused = Boolean(cursor) && emptyPages >= MAX_EMPTY_PAGES
  const continueScan = () => setEmptyPages(0)

  // Near the end of what is loaded: the next page appends behind the clips
  // already queued, so the visible and upcoming clips never change.
  useEffect(() => {
    if (load !== 'ready' || !cursor || loadingMore || moreFailed || scanPaused || !online) return
    if (items.length - 1 - index > FEED_PREFETCH_REMAINING) return
    void fetchPage(cursor, false)
  }, [load, cursor, loadingMore, moreFailed, scanPaused, online, items.length, index, fetchPage])

  const moveTo = useCallback((next: Attempt) => setSelectedId(next.id), [])

  // Explicit choices get their own acknowledgement. A stale impression in
  // the playback queue must never discard a hide or confirm an unsaved one.
  const choose = useCallback(async (choice: Choice) => {
    const { item, position, kind } = choice
    const id = item.impression_id
    if (saving.current || feedAccount.current !== account) return
    saving.current = true
    setNotice({ choice, state: 'pending' })
    try {
      await saveFeedChoice(id, kind, choice.version)
      if (feedAccount.current !== account) return
      const active = selection.current
      if (kind === 'hide') {
        setUndoChoice({ ...choice, kind: 'undo_hide' })
        if (active.current?.impression_id === id) {
          hidingRef.current = id
          const next = active.items[active.index + 1] ?? active.items[active.index - 1]
          setSelectedId(next?.attempt.id ?? null)
        }
        setItems(list => list.filter(entry => entry.attempt.id !== item.attempt.id))
      } else if (kind === 'undo_hide') {
        setUndoChoice(null)
        // Restoring a clip is not a deliberate replay.
        viewedRef.current.delete(id)
        setItems(list => list.some(entry => entry.attempt.id === item.attempt.id)
          ? list : [...list.slice(0, position), item, ...list.slice(position)])
        setSelectedId(item.attempt.id)
      } else {
        setMore(set => new Set(set).add(id))
      }
      setNotice({ choice, state: 'saved' })
    } catch (error) {
      if (kind === 'undo_hide' && error instanceof FeedError && (error.expired || error.status === 409)) {
        setUndoChoice(null)
      }
      setNotice({ choice, state: error instanceof FeedError && (error.expired || error.status === 409) ? 'expired' : 'failed' })
    } finally {
      saving.current = false
    }
  }, [account, feedAccount])

  const hide = () => {
    if (!current || saving.current) return
    const id = current.impression_id
    const version = (hideVersions.current.get(id) ?? 0) + 1
    hideVersions.current.set(id, version)
    void choose({ item: current, position: index, kind: 'hide', version })
  }
  const askMore = () => {
    if (current && !more.has(current.impression_id)) void choose({ item: current, position: index, kind: 'more' })
  }

  // After the tab slide, the For You player gives way to the shell while the
  // "Mes plongeons" clip resolves (a library request when none is remembered).
  const [leaving, setLeaving] = useState(false)
  const switchRef = useRef(0)
  const showMine = useCallback(async () => {
    const active = selection.current
    kept = { account, items: active.items, selectedId: active.current?.attempt.id ?? null, cursor, at: Date.now() }
    rememberPlayerTab('mine')
    const attempt = ++switchRef.current
    const pending = mineClip()
    await tabSlide()
    if (attempt !== switchRef.current) return
    setLeaving(true)
    const id = await pending
    if (attempt !== switchRef.current) return
    navigate(id ? mineClipUrl(id) : MINE_LIBRARY, { state: { ...MINE_STATE, ...switchedFeedState(location.state) } })
  }, [account, cursor, location.state, navigate])
  // "Pour vous" tapped again before "Mes plongeons" opened: stay here.
  const stayForYou = useCallback(() => {
    switchRef.current++
    kept = null
    rememberPlayerTab('forYou')
    setLeaving(false)
  }, [])

  // Leaving the player (or this page) cancels a pending tab switch.
  useEffect(() => () => { switchRef.current++ }, [])
  const close = useCallback(() => {
    switchRef.current++
    const from = (location.state as { from?: string } | null)?.from
    const steps = playerExitSteps(location.state)
    if (from) navigate(from, { replace: true })
    else if (steps) navigate(-steps)
    else navigate('/dives', { replace: true })
  }, [location.state, navigate])

  useEffect(() => {
    if (!current) emptyUndoButton?.focus()
  }, [current, emptyUndoButton])

  const atEnd = !cursor && index === items.length - 1
  const undoStatus = undoChoice && notice?.state !== 'pending' && (
    <span className="clip-feed-pill">
      <button type="button" ref={current ? undefined : setEmptyUndoButton} onClick={() => void choose(undoChoice)}>
        {t('forYou.undo')}
      </button>
    </span>
  )
  const choiceStatus = notice && (
    <span className="clip-feed-pill">
      {notice.state === 'pending' ? t('forYou.saving')
        : notice.state === 'failed' ? <>{t('forYou.saveError')}
          <button type="button" onClick={() => void choose(notice.choice)}>{t('common.retry')}</button></>
        : notice.state === 'expired' ? <>{t('forYou.expired')}
          <button type="button" onClick={() => window.location.reload()}>{t('forYou.refresh')}</button></>
        : notice.choice.kind === 'more' ? t('forYou.moreDone')
        : notice.choice.kind === 'undo_hide' ? t('forYou.restored')
        : t('forYou.hidden')}
    </span>
  )
  const pagingStatus = !online ? <span className="clip-feed-pill"><WifiOff size={15} aria-hidden="true" />{t('forYou.offline')}</span>
      : moreFailed && items.length - 1 - index <= 1 ? (
        <span className="clip-feed-pill">
          {t('forYou.moreError')}
          <button type="button" onClick={() => setMoreFailed(false)}>{t('common.retry')}</button>
        </span>
      ) : scanPaused && index === items.length - 1 ? (
        <span className="clip-feed-pill">
          <button type="button" onClick={continueScan}>{t('forYou.continueSearch')}</button>
        </span>
      ) : loadingMore && index === items.length - 1 ? <span className="clip-feed-pill is-loading">{t('forYou.loadingMore')}</span>
        : atEnd ? <span className="clip-feed-pill">{t('forYou.end')}</span> : null

  const feed: ClipFeed | undefined = current ? {
    title: t('forYou.title'),
    onVideo: (attemptId, video) => {
      videoRef.current = { attemptId, video }
      const watch = watchRef.current
      if (watch?.attemptId === attemptId) watch.tracker.attach(video)
    },
    onCoveredChange: (covered) => {
      coveredRef.current = covered
      watchRef.current?.tracker.setCovered(covered)
    },
    onSocial: (attemptId) => {
      const item = items.find(entry => entry.attempt.id === attemptId)
      if (item) record(item.impression_id, 'social')
    },
    saving: notice?.state === 'pending',
    more: more.has(current.impression_id),
    onMore: askMore,
    onHide: hide,
    onUserSeek: (video, target, source) => watchRef.current?.tracker.noteUserSeek(video, target, source),
    status: <>{choiceStatus}{undoStatus}{pagingStatus}</>,
  } : undefined

  // Everything loaded was hidden, and more is on its way.
  const refilling = load === 'ready' && !current && Boolean(cursor) && !moreFailed && !scanPaused && online
  // Closing steps back to the page that opened the player (no return address): say "Back".
  const backLabel = !(location.state as { from?: string } | null)?.from && playerExitSteps(location.state) ? t('common.back') : undefined
  if (leaving) return <PlayerShell active="mine" onSelect={stayForYou} onClose={close} backLabel={backLabel} />
  const selectTab = (tab: PlayerTab) => (tab === 'mine' ? void showMine() : stayForYou())
  const shell = <PlayerShell active="forYou" onSelect={selectTab} onClose={close} message={t('forYou.loading')} backLabel={backLabel} />
  if (load === 'loading' || (refilling && !choiceStatus && !undoStatus)) return shell
  if (load !== 'ready' || !current || !feed) {
    const failed = load === 'error' || moreFailed
    const empty = load === 'ready' && !cursor && !seenAnyRef.current
    return (
      <FeedState
        action={load === 'ready' ? <>{choiceStatus}{undoStatus}</> : null}
        title={load === 'unavailable' ? t('forYou.unavailable') : failed ? t('forYou.errorTitle') : empty ? t('forYou.emptyTitle') : cursor ? t('forYou.searchTitle') : t('forYou.end')}
        body={empty && !failed ? t('forYou.emptyBody') : null}
        retry={failed ? () => (moreFailed ? setMoreFailed(false) : setReloadKey(value => value + 1)) : null}
        continueSearch={scanPaused && online ? continueScan : null}
        offline={!online}
      />
    )
  }
  return (
    <Suspense fallback={shell}>
      <ClipViewer
        attempt={current.attempt}
        attempts={attempts}
        onClose={close}
        backLabel={backLabel}
        onMove={moveTo}
        playbackRate={playbackRate}
        onPlaybackRateChange={setPlaybackRate}
        onUpdate={updated => {
          clearLibraryCache()
          setItems(list => list.map(item => item.attempt.id === updated.id ? { ...item, attempt: updated } : item))
        }}
        onDelete={() => {
          clearLibraryCache()
          hidingRef.current = current.impression_id
          const following = items[index + 1] ?? items[index - 1] ?? null
          setSelectedId(following ? following.attempt.id : null)
          setItems(list => list.filter(item => item.impression_id !== current.impression_id))
        }}
        feed={feed}
        feedTabs={{ active: 'forYou', onSelect: selectTab }}
      />
    </Suspense>
  )
}

function FeedState({ title, body, retry, offline, action, continueSearch }: { continueSearch: (() => void) | null; action: React.ReactNode; title: string; body: string | null; retry: (() => void) | null; offline: boolean }) {
  const { t } = useTranslation()
  return (
    <section className="mx-auto flex min-h-[60vh] max-w-md flex-col items-center justify-center px-4 text-center" aria-labelledby="for-you-state">
      <span className="mb-4 inline-flex h-14 w-14 items-center justify-center rounded-full bg-app-accent-soft text-app-accent" aria-hidden="true">
        {offline ? <WifiOff size={26} /> : <Sparkles size={26} />}
      </span>
      <h1 id="for-you-state" className="text-xl font-semibold text-app-text">{title}</h1>
      {offline && <p className="mt-2 text-sm text-app-muted">{t('forYou.offline')}</p>}
      {action && <div role="status">{action}</div>}
      {body && <p className="mt-2 text-sm leading-6 text-app-muted">{body}</p>}
      <div className="mt-6 flex flex-wrap justify-center gap-3">
        {retry && (
          <button type="button" onClick={retry} className="touch-target rounded-xl border border-app-accent bg-app-accent px-4 text-sm font-semibold text-[var(--app-accent-ink)]">
            {t('common.retry')}
          </button>
        )}
        {continueSearch && (
          <button type="button" onClick={continueSearch} className="touch-target rounded-xl border border-app-accent bg-app-accent px-4 text-sm font-semibold text-[var(--app-accent-ink)]">
            {t('forYou.continueSearch')}
          </button>
        )}
        <Link to="/dives" className="touch-target inline-flex items-center rounded-xl border border-app bg-app-panel px-4 text-sm font-medium text-app-text">
          {t('notFound.backToLibrary')}
        </Link>
      </div>
    </section>
  )
}
