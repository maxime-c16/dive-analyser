import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { ArrowLeft, Ban, ChevronLeft, ChevronRight, Play, Users } from 'lucide-react'
import PageLoading from '../components/PageLoading'
import {
  applyDiverBoard,
  getClipTriageCandidate,
  getDiverBoard,
  listClipTriageDivers,
  listDiverBoardSessions,
  type DiverBoard as Board,
  type DiverBoardAction,
  type DiverBoardItem,
  type DiverBoardSession,
} from '../services/clipTriageApi'
import './DiverBoard.css'

type Diver = { id: number; display_name: string }
type Clip = { id: number; url: string; start: number; end: number }

const DIVER_LIMIT = 12
const COLOURS = ['#54beab', '#f2a65a', '#8fb4ff', '#e58fb5', '#c9d65c', '#b69cff', '#ff8f7a', '#6fd3e8']

/**
 * DiverID: one take-off picture at a time, one tap on a name, next picture.
 * Recognising someone on a still is much faster than playing the clip, and a
 * single picture on screen keeps the attention on one decision.
 */
export default function DiverBoard() {
  const { t } = useTranslation()
  const [search, setSearch] = useSearchParams()
  const sessionId = Number(search.get('session')) || null

  const [sessions, setSessions] = useState<DiverBoardSession[] | null>(null)
  const [board, setBoard] = useState<Board | null>(null)
  const [queue, setQueue] = useState<number[]>([])
  const [at, setAt] = useState(0)
  const [rejected, setRejected] = useState<Set<number>>(new Set())
  const [divers, setDivers] = useState<Diver[]>([])
  const [found, setFound] = useState<Diver[]>([])
  const [query, setQuery] = useState('')
  const [error, setError] = useState('')
  const [clip, setClip] = useState<Clip | null>(null)
  // Several divers in one clip: null while naming one diver per tap.
  const [several, setSeveral] = useState<Diver[] | null>(null)
  // Going through the set-aside clips again, after the pile.
  const [reviewing, setReviewing] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    listDiverBoardSessions(controller.signal)
      .then((list) => {
        setSessions(list)
        if (sessionId == null && list[0]) setSearch({ session: String(list[0].session_id) }, { replace: true })
      })
      .catch(() => { if (!controller.signal.aborted) setError(t('clipTriage.loadError')) })
    return () => controller.abort()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (sessionId == null) return
    const controller = new AbortController()
    setBoard(null)
    setRejected(new Set())
    setAt(0)
    setReviewing(false)
    Promise.all([
      getDiverBoard(sessionId, controller.signal),
      listClipTriageDivers({ session_id: sessionId, limit: DIVER_LIMIT }, controller.signal).catch(() => ({ items: [] as Diver[] })),
    ])
      .then(([next, page]) => {
        // Name buttons keep their place for the whole visit: divers already named here first.
        const count = new Map<number, number>()
        for (const item of next.items) for (const id of item.diver_ids) count.set(id, (count.get(id) ?? 0) + 1)
        const list = next.divers.filter((diver) => count.has(diver.id))
          .sort((a, b) => (count.get(b.id) ?? 0) - (count.get(a.id) ?? 0))
        for (const diver of page.items) if (!list.some((known) => known.id === diver.id)) list.push(diver)
        setDivers(list.map(({ id, display_name }) => ({ id, display_name })))
        setBoard(next)
        setQueue(next.items.filter((item) => item.diver_ids.length === 0 && !item.skipped).map((item) => item.id))
      })
      .catch(() => { if (!controller.signal.aborted) setError(t('clipTriage.loadError')) })
    return () => controller.abort()
  }, [sessionId, t])

  useEffect(() => {
    if (!query || sessionId == null) return setFound([])
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      listClipTriageDivers({ q: query, session_id: sessionId, limit: DIVER_LIMIT }, controller.signal)
        .then((page) => setFound(page.items))
        .catch(() => undefined)
    }, 200)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [sessionId, query])

  const byId = useMemo(() => new Map((board?.items ?? []).map((item) => [item.id, item])), [board])
  const current = byId.get(queue[at])
  const open = (item: DiverBoardItem) => item.diver_ids.length === 0 && !rejected.has(item.id)
  // The pile: unnamed and not set aside. Set-aside clips are counted apart and offered at the end.
  const left = (board?.items ?? []).filter((item) => open(item) && !item.skipped).map((item) => item.id)
  const aside = (board?.items ?? []).filter((item) => open(item) && item.skipped).map((item) => item.id)
  const total = (board?.items.length ?? 0) - rejected.size
  const todo = reviewing ? aside : left

  // A wide picture does not show who dives: play the clip straight away.
  const currentId = current?.id
  const needsClip = current != null && current.kind !== 'diver'
  const play = useCallback(async (id: number) => {
    try {
      const candidate = await getClipTriageCandidate(id)
      const inPreview = candidate.preview_url && candidate.preview_start_s != null
      setClip(inPreview
        ? { id, url: candidate.preview_url as string, start: 0, end: 0 }
        : { id, url: candidate.video_play_url, start: candidate.start_s, end: candidate.end_s })
    } catch {
      setError(t('clipTriage.loadError'))
    }
  }, [t])
  useEffect(() => {
    setClip(null)
    setSeveral(null)
    if (currentId != null && needsClip) void play(currentId)
  }, [currentId, needsClip, play])

  async function save(id: number, action: DiverBoardAction, named: Diver[] = [], synchro = false) {
    const before = board?.items.find((item) => item.id === id)
    if (!board || !before) return
    const wasOut = rejected.has(id)
    setError('')
    setQuery('')
    setSeveral(null)
    const fresh = named.filter((diver) => !divers.some((known) => known.id === diver.id))
    if (fresh.length) setDivers([...divers, ...fresh])
    const put = (item: DiverBoardItem, out: boolean) => {
      setRejected((prev) => {
        const next = new Set(prev)
        if (out) next.add(id); else next.delete(id)
        return next
      })
      setBoard((prev) => prev && { ...prev, items: prev.items.map((old) => (old.id === id ? item : old)) })
    }
    put({ ...before, diver_ids: named.map((diver) => diver.id), skipped: action === 'skip', synchro }, action === 'reject')
    setAt((value) => value + 1)
    const others = named.slice(1).map((diver) => diver.id)
    let failed = 1
    try {
      failed = (await applyDiverBoard([id], action, named[0]?.id, !others.length ? {}
        : synchro ? { sync_partner_id: others[0] } : { additional_diver_ids: others })).failed
    } catch { /* reported below */ }
    if (failed) {
      // Not saved: put the card back as it was and say so.
      setError(t('clipTriage.boardFailed', { count: failed }))
      put(before, wasOut)
    }
  }

  function pick(diver: Diver) {
    if (!current) return
    if (!several) return void save(current.id, 'assign', [diver])
    setQuery('')
    setSeveral(several.some((one) => one.id === diver.id)
      ? several.filter((one) => one.id !== diver.id) : [...several, diver])
  }

  const shown = query ? found : divers
  const keys = useRef({ current, shown, save, pick })
  keys.current = { current, shown, save, pick }
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      const target = event.target as HTMLElement | null
      if (target && /^(INPUT|SELECT|TEXTAREA)$/.test(target.tagName)) return
      if (event.metaKey || event.ctrlKey || event.altKey) return
      const now = keys.current
      if (event.key === 'ArrowLeft' || event.key === 'Backspace') setAt((value) => Math.max(0, value - 1))
      else if (!now.current) return
      else if (event.key === 'ArrowRight' || event.key === ' ') void now.save(now.current.id, 'skip')
      else if (event.key === 'x') void now.save(now.current.id, 'reject')
      else if (/^[1-9]$/.test(event.key) && now.shown[Number(event.key) - 1]) {
        now.pick(now.shown[Number(event.key) - 1])
      } else return
      event.preventDefault()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  if (sessions == null && !error) return <PageLoading />

  const done = total - left.length - (reviewing ? aside.length : 0)
  const upcoming = [queue[at + 1], queue[at + 2]].map((id) => byId.get(id)?.card_url).filter(Boolean) as string[]
  return (
    <div className="diver-board">
      <header className="diver-board-header">
        <Link to="/triage" className="diver-board-icon" aria-label={t('clipTriage.boardBack')}>
          <ArrowLeft size={18} aria-hidden />
        </Link>
        <h1>DiverID</h1>
        {sessions && sessions.length > 0 && (
          <select
            aria-label={t('clipTriage.filterSession')}
            className="app-input min-h-[38px] py-1 text-xs"
            value={sessionId ?? ''}
            onChange={(event) => setSearch({ session: event.target.value }, { replace: true })}
          >
            {sessions.map((session) => (
              <option key={session.session_id} value={session.session_id}>
                {session.title || session.date} ({session.pending + session.skipped})
              </option>
            ))}
          </select>
        )}
      </header>

      {board && total > 0 && (
        <div className="diver-board-progress">
          <progress value={done} max={total} aria-label={t('clipTriage.boardLeft', { count: todo.length })} />
          <span className="tabular-nums">{t('clipTriage.boardLeft', { count: todo.length })}</span>
        </div>
      )}

      {error && <p className="diver-board-error" role="alert">{error}</p>}
      {board && !board.complete && <p className="diver-board-error" role="alert">{t('clipTriage.boardPartial')}</p>}
      {sessions && sessions.length === 0 && <p className="diver-board-empty">{t('clipTriage.boardEmpty')}</p>}
      {sessionId != null && !board && !error && <PageLoading />}

      {board && !current && (
        <div className="diver-board-empty">
          <p>{left.length ? t('clipTriage.boardLeft', { count: left.length }) : t('clipTriage.boardDone')}</p>
          {left.length > 0 && (
            <button type="button" className="diver-board-name" onClick={() => { setQueue(left); setAt(0); setReviewing(false) }}>
              {t('clipTriage.boardLeft', { count: left.length })}
            </button>
          )}
          {aside.length > 0 && (
            <button type="button" className="diver-board-name" onClick={() => { setQueue(aside); setAt(0); setReviewing(true) }}>
              {t('clipTriage.boardReview', { count: aside.length })}
            </button>
          )}
        </div>
      )}

      {board && current && (
        <>
          <div className="diver-board-stage" data-kind={current.kind ?? 'none'}>
            {clip && clip.id === current.id ? (
              <video
                key={clip.url}
                src={clip.end ? `${clip.url}#t=${clip.start.toFixed(2)},${clip.end.toFixed(2)}` : clip.url}
                poster={current.card_url ?? undefined}
                autoPlay
                muted
                playsInline
                loop={!clip.end}
                onTimeUpdate={(event) => {
                  const video = event.currentTarget
                  if (clip.end && video.currentTime >= clip.end) video.currentTime = clip.start
                }}
              />
            ) : (
              <button type="button" aria-label={t('clipTriage.boardPlay')} onClick={() => void play(current.id)}>
                {current.card_url && <img src={current.card_url} alt="" draggable={false} />}
                <span className="diver-board-play" aria-hidden><Play size={16} /></span>
              </button>
            )}
          </div>

          <div className="diver-board-names">
            {shown.map((diver, index) => (
              <button
                key={diver.id}
                type="button"
                className="diver-board-name"
                style={{ '--diver': COLOURS[index % COLOURS.length] } as React.CSSProperties}
                aria-pressed={several ? several.some((one) => one.id === diver.id) : current.diver_ids.includes(diver.id)}
                data-likely={current.diver_ids.length === 0 && current.hint_diver_id === diver.id || undefined}
                onClick={() => pick(diver)}
              >
                {index < 9 && <kbd>{index + 1}</kbd>}
                {diver.display_name}
              </button>
            ))}
            <input
              type="search"
              className="app-input"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder={t('clipTriage.boardSearch')}
              aria-label={t('clipTriage.boardSearch')}
            />
            <button type="button" className="diver-board-name" data-quiet aria-pressed={several != null}
              onClick={() => setSeveral(several ? null : [])}>
              <Users size={16} aria-hidden /> {t('clipTriage.boardSeveral')}
            </button>
          </div>
          {several && (
            <div className="diver-board-names">
              <button type="button" className="diver-board-name" data-go disabled={several.length !== 2}
                onClick={() => void save(current.id, 'assign', several, true)}>
                {t('clipTriage.boardSynchro')}
              </button>
              <button type="button" className="diver-board-name" data-go disabled={several.length < 2}
                onClick={() => void save(current.id, 'assign', several)}>
                {t('clipTriage.boardSeparate')}
              </button>
            </div>
          )}
        </>
      )}

      {board && (current || at > 0) && (
        <div className="diver-board-foot">
          <button type="button" disabled={at === 0} onClick={() => setAt(at - 1)}>
            <ChevronLeft size={16} aria-hidden /> {t('clipTriage.boardPrev')}
          </button>
          {current && (
            <>
              <button type="button" aria-pressed={rejected.has(current.id)} onClick={() => void save(current.id, 'reject')}>
                <Ban size={15} aria-hidden /> {t('clipTriage.boardReject')}
              </button>
              <button type="button" aria-pressed={current.skipped} onClick={() => void save(current.id, 'skip')}>
                {t('clipTriage.boardPass')} <ChevronRight size={16} aria-hidden />
              </button>
            </>
          )}
        </div>
      )}

      {upcoming.map((url) => <link key={url} rel="preload" as="image" href={url} />)}
    </div>
  )
}
