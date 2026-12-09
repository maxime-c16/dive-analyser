import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { ArrowLeft, Ban, Check, Play } from 'lucide-react'
import PageLoading from '../components/PageLoading'
import {
  applyDiverBoard,
  getClipTriageCandidate,
  getDiverBoard,
  listClipTriageDivers,
  listDiverBoardSessions,
  type DiverBoard as Board,
  type DiverBoardAction,
  type DiverBoardSession,
} from '../services/clipTriageApi'
import './DiverBoard.css'

type Brush = { id: number; display_name: string }
type Clip = { id: number; url: string; start: number; end: number }
type Filter = 'todo' | 'all'

const BRUSH_LIMIT = 12
const REJECT = -1
const COLOURS = ['#54beab', '#f2a65a', '#8fb4ff', '#e58fb5', '#c9d65c', '#b69cff', '#ff8f7a', '#6fd3e8']
const REFRESH_MS = 1200

/**
 * DiverID board: every clip of a session as one take-off picture, in recording
 * order. One diver is "in hand"; each card tapped takes that name at once and
 * keeps showing it. Nothing is selected, nothing waits for a confirmation.
 */
export default function DiverBoard() {
  const { t } = useTranslation()
  const [search, setSearch] = useSearchParams()
  const sessionId = Number(search.get('session')) || null

  const [sessions, setSessions] = useState<DiverBoardSession[] | null>(null)
  const [board, setBoard] = useState<Board | null>(null)
  const [brushes, setBrushes] = useState<Brush[]>([])
  const [query, setQuery] = useState('')
  const [brush, setBrush] = useState<number | null>(null)
  const [filter, setFilter] = useState<Filter>('all')
  const [rejected, setRejected] = useState<Set<number>>(new Set())
  const [touched, setTouched] = useState<Set<number>>(new Set())
  const [nudge, setNudge] = useState(false)
  const [error, setError] = useState('')
  const [clip, setClip] = useState<Clip | null>(null)
  const anchor = useRef<number | null>(null)
  const dialog = useRef<HTMLDialogElement>(null)
  const reload = useRef(0)
  const saving = useRef(0)
  const refresh = useRef<number | undefined>(undefined)
  const colours = useRef(new Map<number, string>())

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

  const loadBoard = useCallback(async () => {
    if (sessionId == null) return
    const ticket = ++reload.current
    try {
      const next = await getDiverBoard(sessionId)
      // A save started meanwhile: what is on screen is newer than this answer.
      if (ticket !== reload.current || saving.current) return
      setBoard((prev) => {
        // Clips just marked "not a dive" left the server's board; keep them so they can be put back.
        const known = new Set(next.items.map((item) => item.id))
        const kept = (prev?.session_id === next.session_id ? prev.items : []).filter((item) => !known.has(item.id))
        return kept.length ? { ...next, items: [...next.items, ...kept].sort((a, b) => a.t - b.t || a.id - b.id) } : next
      })
    } catch {
      if (ticket === reload.current) setError(t('clipTriage.loadError'))
    }
  }, [sessionId, t])

  useEffect(() => {
    setBoard(null)
    setRejected(new Set())
    setTouched(new Set())
    anchor.current = null
    void loadBoard()
    return () => window.clearTimeout(refresh.current)
  }, [loadBoard])

  useEffect(() => {
    if (sessionId == null) return
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      listClipTriageDivers({ q: query, session_id: sessionId, limit: BRUSH_LIMIT }, controller.signal)
        .then((page) => setBrushes(page.items))
        .catch(() => undefined)
    }, query ? 200 : 0)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [sessionId, query])

  const names = useMemo(() => {
    const map = new Map<number, string>()
    for (const diver of board?.divers ?? []) map.set(diver.id, diver.display_name)
    for (const diver of brushes) map.set(diver.id, diver.display_name)
    return map
  }, [board, brushes])

  const tally = useMemo(() => {
    const map = new Map<number, number>()
    let unnamed = 0
    for (const item of board?.items ?? []) {
      if (rejected.has(item.id)) continue
      if (item.diver_ids.length === 0) unnamed += 1
      for (const id of item.diver_ids) map.set(id, (map.get(id) ?? 0) + 1)
    }
    return { map, unnamed }
  }, [board, rejected])

  // Divers already named in this session come first, then the suggested ones.
  const chips = useMemo(() => {
    const list: Brush[] = []
    const seen = new Set<number>()
    const add = (diver: Brush) => {
      if (!seen.has(diver.id)) { seen.add(diver.id); list.push(diver) }
    }
    if (!query) for (const diver of board?.divers ?? []) if (tally.map.has(diver.id)) add(diver)
    for (const diver of brushes) add(diver)
    if (brush != null && brush !== REJECT && !seen.has(brush) && names.has(brush)) {
      list.unshift({ id: brush, display_name: names.get(brush) as string })
    }
    return list
  }, [brushes, board, brush, query, tally, names])

  function colour(id: number) {
    if (!colours.current.has(id)) colours.current.set(id, COLOURS[colours.current.size % COLOURS.length])
    return colours.current.get(id) as string
  }

  async function save(ids: number[], action: DiverBoardAction, diverId?: number) {
    if (!board || ids.length === 0) return
    const before = board.items
    const set = new Set(ids)
    setError('')
    setTouched((prev) => new Set([...prev, ...ids]))
    setRejected((prev) => {
      const next = new Set(prev)
      for (const id of ids) if (action === 'reject') next.add(id); else next.delete(id)
      return next
    })
    setBoard({
      ...board,
      items: before.map((item) => (set.has(item.id)
        ? { ...item, diver_ids: action === 'assign' ? [diverId as number] : [], hint_diver_id: action === 'assign' ? null : item.hint_diver_id }
        : item)),
    })
    window.clearTimeout(refresh.current)
    saving.current += 1
    let failed = 0
    try {
      failed = (await applyDiverBoard(ids, action, diverId)).failed
    } catch {
      failed = ids.length
    }
    saving.current -= 1
    if (failed) setError(t('clipTriage.boardFailed', { count: failed }))
    // The server's board is the truth: refreshed at once after a refusal, quietly otherwise.
    if (!saving.current) refresh.current = window.setTimeout(() => void loadBoard(), failed ? 0 : REFRESH_MS)
  }

  function tap(id: number, range: boolean) {
    if (!board) return
    if (brush == null) {
      setNudge(true)
      window.setTimeout(() => setNudge(false), 700)
      return
    }
    const item = board.items.find((entry) => entry.id === id)
    if (!item) return
    const from = anchor.current
    anchor.current = id
    const mine = brush === REJECT ? rejected.has(id) : item.diver_ids.length === 1 && item.diver_ids[0] === brush
    if (range && from != null && from !== id) {
      const ids = shown.map((entry) => entry.id)
      const [a, b] = [ids.indexOf(from), ids.indexOf(id)].sort((x, y) => x - y)
      if (a >= 0) return void save(ids.slice(a, b + 1), brush === REJECT ? 'reject' : 'assign', brush === REJECT ? undefined : brush)
    }
    if (mine) void save([id], 'reset')
    else if (brush === REJECT) void save([id], 'reject')
    else void save([id], 'assign', brush)
  }

  async function play(id: number) {
    try {
      const candidate = await getClipTriageCandidate(id)
      const inPreview = candidate.preview_url && candidate.preview_start_s != null
      setClip(inPreview
        ? { id, url: candidate.preview_url as string, start: 0, end: 0 }
        : { id, url: candidate.video_play_url, start: candidate.start_s, end: candidate.end_s })
      dialog.current?.showModal()
    } catch {
      setError(t('clipTriage.loadError'))
    }
  }

  const shown = useMemo(
    () => (board?.items ?? []).filter((item) => filter === 'all' || touched.has(item.id) || item.diver_ids.length === 0),
    [board, filter, touched],
  )

  const keys = useRef(chips)
  keys.current = chips
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      const target = event.target as HTMLElement | null
      if (target && /^(INPUT|SELECT|TEXTAREA)$/.test(target.tagName)) return
      if (event.metaKey || event.ctrlKey || event.altKey || dialog.current?.open) return
      if (event.key === 'Escape') setBrush(null)
      else if (/^[1-9]$/.test(event.key) && keys.current[Number(event.key) - 1]) setBrush(keys.current[Number(event.key) - 1].id)
      else return
      event.preventDefault()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  if (sessions == null && !error) return <PageLoading />

  const brushName = brush != null && brush !== REJECT ? names.get(brush) : undefined
  const step = brush == null
    ? t('clipTriage.boardPickDiver')
    : brush === REJECT ? t('clipTriage.boardTapReject') : t('clipTriage.boardTap', { name: brushName })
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
        {board && (
          <div className="diver-board-scope" role="group" aria-label={t('clipTriage.boardScope')}>
            <button type="button" aria-pressed={filter === 'todo'} onClick={() => { setFilter('todo'); setTouched(new Set()) }}>
              {t('clipTriage.boardPending')} <span className="tabular-nums">{tally.unnamed}</span>
            </button>
            <button type="button" aria-pressed={filter === 'all'} onClick={() => setFilter('all')}>
              {t('clipTriage.boardAll')} <span className="tabular-nums">{board.items.length - rejected.size}</span>
            </button>
          </div>
        )}
      </header>

      {sessionId != null && (
        <div className="diver-board-hand" data-nudge={nudge || undefined}>
          <p className="diver-board-step" aria-live="polite">{step}</p>
          <div className="diver-board-brushes">
            {chips.map((diver, index) => (
              <button
                key={diver.id}
                type="button"
                className="diver-board-brush"
                style={{ '--diver': colour(diver.id) } as React.CSSProperties}
                aria-pressed={brush === diver.id}
                onClick={() => { setBrush(brush === diver.id ? null : diver.id); anchor.current = null }}
              >
                {index < 9 && <kbd>{index + 1}</kbd>}
                {diver.display_name}
                {tally.map.has(diver.id) && <span className="tabular-nums">{tally.map.get(diver.id)}</span>}
              </button>
            ))}
            <input
              type="search"
              className="app-input min-h-[38px] py-1 text-xs"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder={t('clipTriage.boardSearch')}
              aria-label={t('clipTriage.boardSearch')}
            />
            <button
              type="button"
              className="diver-board-brush"
              data-reject
              aria-pressed={brush === REJECT}
              onClick={() => { setBrush(brush === REJECT ? null : REJECT); anchor.current = null }}
            >
              <Ban size={14} aria-hidden /> {t('clipTriage.boardReject')}
            </button>
          </div>
        </div>
      )}

      {error && <p className="diver-board-error" role="alert">{error}</p>}

      {sessions && sessions.length === 0 && <p className="diver-board-empty">{t('clipTriage.boardEmpty')}</p>}
      {board && shown.length === 0 && <p className="diver-board-empty">{t('clipTriage.boardEmpty')}</p>}
      {sessionId != null && !board && !error && <PageLoading />}

      {board && shown.length > 0 && (
        <ol className="diver-board-grid" data-hand={brush != null || undefined}>
          {shown.map((item, index) => {
            const out = rejected.has(item.id)
            const mine = brush === REJECT ? out : brush != null && item.diver_ids.includes(brush)
            const maybe = !out && brush != null && item.diver_ids.length === 0 && item.hint_diver_id === brush
            const label = out
              ? t('clipTriage.boardReject')
              : item.diver_ids.map((id) => names.get(id) ?? '…').join(' + ')
            return (
              <li
                key={item.id}
                className="diver-board-card"
                data-kind={item.kind ?? 'none'}
                data-state={out ? 'out' : item.diver_ids.length ? 'named' : 'open'}
                data-mine={mine || undefined}
                data-maybe={maybe || undefined}
                style={item.diver_ids.length && !out ? { '--diver': colour(item.diver_ids[0]) } as React.CSSProperties : undefined}
              >
                <button
                  type="button"
                  className="diver-board-pick"
                  aria-pressed={mine}
                  aria-label={[t('clipTriage.boardCard', { n: index + 1 }), label].filter(Boolean).join(' · ')}
                  onClick={(event) => tap(item.id, event.shiftKey)}
                >
                  {item.card_url
                    ? <img src={item.card_url} alt="" loading="lazy" decoding="async" draggable={false} />
                    : <span className="diver-board-blank" aria-hidden>{index + 1}</span>}
                  {label && <span className="diver-board-name">{label}</span>}
                  {maybe && <span className="diver-board-maybe">{t('clipTriage.boardMaybe', { name: brushName })}</span>}
                </button>
                <button
                  type="button"
                  className="diver-board-play"
                  aria-label={t('clipTriage.boardPlay', { n: index + 1 })}
                  onClick={() => void play(item.id)}
                >
                  <Play size={12} aria-hidden />
                </button>
              </li>
            )
          })}
        </ol>
      )}

      <dialog ref={dialog} className="diver-board-dialog" onClose={() => setClip(null)}
        onClick={(event) => { if (event.target === dialog.current) dialog.current?.close() }}>
        {clip && (
          <>
            <video
              key={clip.url}
              src={clip.end ? `${clip.url}#t=${clip.start.toFixed(2)},${clip.end.toFixed(2)}` : clip.url}
              autoPlay
              muted
              playsInline
              controls
              loop={!clip.end}
              onTimeUpdate={(event) => {
                const video = event.currentTarget
                if (clip.end && video.currentTime >= clip.end) video.currentTime = clip.start
              }}
            />
            {brush != null && (
              <button
                type="button"
                className="diver-board-primary"
                onClick={() => {
                  void save([clip.id], brush === REJECT ? 'reject' : 'assign', brush === REJECT ? undefined : brush)
                  dialog.current?.close()
                }}
              >
                {brush === REJECT ? <Ban size={15} aria-hidden /> : <Check size={15} aria-hidden />}
                {brush === REJECT ? t('clipTriage.boardReject') : brushName}
              </button>
            )}
          </>
        )}
      </dialog>
    </div>
  )
}
