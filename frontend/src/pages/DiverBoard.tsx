import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { ArrowLeft, Check, Play, Undo2, X } from 'lucide-react'
import PageLoading from '../components/PageLoading'
import {
  applyDiverBoard,
  getClipTriageCandidate,
  getDiverBoard,
  listClipTriageDivers,
  listDiverBoardSessions,
  type DiverBoard as Board,
  type DiverBoardAction,
  type DiverBoardScope,
  type DiverBoardSession,
} from '../services/clipTriageApi'
import './DiverBoard.css'

type Brush = { id: number; display_name: string }
type Clip = { url: string; start: number; end: number }

const BRUSH_LIMIT = 12

/**
 * DiverID board: every unnamed clip of a session as one take-off picture of
 * the diver, in recording order. Pick a diver, tap their cards, name them in
 * one go. The clip itself is only played when a picture is not enough.
 */
export default function DiverBoard() {
  const { t } = useTranslation()
  const [search, setSearch] = useSearchParams()
  const sessionId = Number(search.get('session')) || null
  const scope: DiverBoardScope = search.get('scope') === 'skipped' ? 'skipped' : 'pending'

  const [sessions, setSessions] = useState<DiverBoardSession[] | null>(null)
  const [board, setBoard] = useState<Board | null>(null)
  const [brushes, setBrushes] = useState<Brush[]>([])
  const [query, setQuery] = useState('')
  const [brush, setBrush] = useState<Brush | null>(null)
  const [selected, setSelected] = useState<Set<number>>(new Set())
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [undo, setUndo] = useState<number[]>([])
  const [clip, setClip] = useState<Clip | null>(null)
  const anchor = useRef<number | null>(null)
  const dialog = useRef<HTMLDialogElement>(null)
  const reload = useRef(0)

  const setParams = useCallback((next: { session?: number; scope?: DiverBoardScope }) => {
    setSearch((prev) => {
      const params = new URLSearchParams(prev)
      if (next.session != null) params.set('session', String(next.session))
      if (next.scope === 'skipped') params.set('scope', 'skipped')
      else if (next.scope) params.delete('scope')
      return params
    }, { replace: true })
  }, [setSearch])

  const loadSessions = useCallback(async (signal?: AbortSignal) => {
    const list = await listDiverBoardSessions(signal)
    setSessions(list)
    return list
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    loadSessions(controller.signal)
      .then((list) => {
        if (sessionId == null && list[0]) {
          setParams({ session: list[0].session_id, scope: list[0].pending ? 'pending' : 'skipped' })
        }
      })
      .catch(() => { if (!controller.signal.aborted) setError(t('clipTriage.loadError')) })
    return () => controller.abort()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const loadBoard = useCallback(async () => {
    if (sessionId == null) return
    const ticket = ++reload.current
    try {
      const next = await getDiverBoard(sessionId, scope)
      if (ticket !== reload.current) return
      setBoard(next)
      setSelected((prev) => {
        const alive = new Set(next.items.map((item) => item.id))
        return new Set([...prev].filter((id) => alive.has(id)))
      })
    } catch {
      if (ticket === reload.current) setError(t('clipTriage.loadError'))
    }
  }, [sessionId, scope, t])

  useEffect(() => {
    setBoard(null)
    setSelected(new Set())
    setUndo([])
    anchor.current = null
    void loadBoard()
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
    for (const diver of board?.hint_divers ?? []) map.set(diver.id, diver.display_name)
    for (const diver of brushes) map.set(diver.id, diver.display_name)
    return map
  }, [board, brushes])

  const chips = useMemo(() => {
    const list: Brush[] = [...brushes]
    const seen = new Set(list.map((diver) => diver.id))
    if (!query) {
      for (const diver of board?.hint_divers ?? []) if (!seen.has(diver.id)) list.push(diver)
    }
    if (brush && !list.some((diver) => diver.id === brush.id)) list.unshift(brush)
    return list
  }, [brushes, board, brush, query])

  const proposed = useMemo(
    () => (brush && board ? board.items.filter((item) => item.hint_diver_id === brush.id).map((item) => item.id) : []),
    [board, brush],
  )

  function toggle(id: number, range: boolean) {
    if (!board) return
    const from = anchor.current
    setSelected((prev) => {
      const next = new Set(prev)
      if (range && from != null && from !== id) {
        const ids = board.items.map((item) => item.id)
        const [a, b] = [ids.indexOf(from), ids.indexOf(id)].sort((x, y) => x - y)
        if (a >= 0) for (const between of ids.slice(a, b + 1)) next.add(between)
      } else if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
    anchor.current = id
  }

  async function run(action: DiverBoardAction, ids: number[]) {
    if (busy || ids.length === 0 || (action === 'assign' && !brush)) return
    setBusy(true)
    setError('')
    try {
      const result = await applyDiverBoard(ids, action, action === 'assign' ? brush?.id : undefined)
      setUndo(action === 'reset' ? [] : result.done)
      if (result.failed) setError(t('clipTriage.boardFailed', { count: result.failed }))
      setSelected(new Set())
      anchor.current = null
      await Promise.all([loadBoard(), loadSessions().catch(() => undefined)])
    } catch {
      setError(t('clipTriage.saveError'))
    } finally {
      setBusy(false)
    }
  }

  async function play(id: number) {
    try {
      const candidate = await getClipTriageCandidate(id)
      const inPreview = candidate.preview_url && candidate.preview_start_s != null
      setClip(inPreview
        ? { url: candidate.preview_url as string, start: 0, end: 0 }
        : { url: candidate.video_play_url, start: candidate.start_s, end: candidate.end_s })
      dialog.current?.showModal()
    } catch {
      setError(t('clipTriage.loadError'))
    }
  }

  const picked = [...selected]
  const keys = useRef({ run, picked, chips, undo, busy })
  keys.current = { run, picked, chips, undo, busy }
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      const target = event.target as HTMLElement | null
      if (target && /^(INPUT|SELECT|TEXTAREA)$/.test(target.tagName)) return
      if (event.metaKey || event.ctrlKey || event.altKey || dialog.current?.open) return
      const now = keys.current
      if (event.key === 'Enter') void now.run('assign', now.picked)
      else if (event.key === 'Escape') setSelected(new Set())
      else if (event.key === 'z' && now.undo.length) void now.run('reset', now.undo)
      else if (/^[1-9]$/.test(event.key) && now.chips[Number(event.key) - 1]) setBrush(now.chips[Number(event.key) - 1])
      else return
      event.preventDefault()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  if (sessions == null && !error) return <PageLoading />

  const count = picked.length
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
            onChange={(event) => setParams({ session: Number(event.target.value) })}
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
            {(['pending', 'skipped'] as const).map((key) => (
              <button key={key} type="button" aria-pressed={scope === key} onClick={() => setParams({ scope: key })}>
                {t(key === 'pending' ? 'clipTriage.boardPending' : 'clipTriage.boardSkipped')}
                <span className="tabular-nums">{board.counts[key]}</span>
              </button>
            ))}
          </div>
        )}
      </header>

      {sessionId != null && (
        <div className="diver-board-brushes">
          <input
            type="search"
            className="app-input min-h-[38px] py-1 text-xs"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={t('clipTriage.boardSearch')}
            aria-label={t('clipTriage.boardSearch')}
          />
          {chips.map((diver, index) => (
            <button
              key={diver.id}
              type="button"
              className="diver-board-brush"
              aria-pressed={brush?.id === diver.id}
              onClick={() => setBrush(brush?.id === diver.id ? null : diver)}
            >
              {index < 9 && <kbd>{index + 1}</kbd>}
              {diver.display_name}
            </button>
          ))}
        </div>
      )}

      {error && <p className="diver-board-error" role="alert">{error}</p>}

      {sessions && sessions.length === 0 && <p className="diver-board-empty">{t('clipTriage.boardEmpty')}</p>}
      {board && board.items.length === 0 && <p className="diver-board-empty">{t('clipTriage.boardEmpty')}</p>}
      {sessionId != null && !board && !error && <PageLoading />}

      {board && board.items.length > 0 && (
        <ol className="diver-board-grid">
          {board.items.map((item, index) => {
            const on = selected.has(item.id)
            const hint = item.hint_diver_id != null ? names.get(item.hint_diver_id) : undefined
            return (
              <li
                key={item.id}
                className="diver-board-card"
                data-kind={item.kind ?? 'none'}
                data-proposed={brush != null && item.hint_diver_id === brush.id || undefined}
              >
                <button
                  type="button"
                  className="diver-board-pick"
                  aria-pressed={on}
                  aria-label={t('clipTriage.boardCard', { n: index + 1 })}
                  onClick={(event) => toggle(item.id, event.shiftKey)}
                  onDoubleClick={() => void play(item.id)}
                >
                  {item.card_url
                    ? <img src={item.card_url} alt="" loading="lazy" decoding="async" draggable={false} />
                    : <span className="diver-board-blank" aria-hidden>{index + 1}</span>}
                  {on && <span className="diver-board-check" aria-hidden><Check size={14} /></span>}
                  {hint && <span className="diver-board-hint">{hint}</span>}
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

      {board && (count > 0 || undo.length > 0 || proposed.length > 0) && (
        <div className="diver-board-bar">
          {count === 0 && proposed.length > 0 && (
            <button type="button" className="diver-board-ghost" onClick={() => setSelected(new Set(proposed))}>
              {t('clipTriage.boardProposed', { count: proposed.length, name: brush?.display_name })}
            </button>
          )}
          {count > 0 && (
            <>
              <button type="button" className="diver-board-icon" aria-label={t('clipTriage.boardClear')}
                onClick={() => setSelected(new Set())}>
                <X size={18} aria-hidden />
              </button>
              <button type="button" className="diver-board-primary" disabled={busy || !brush}
                onClick={() => void run('assign', picked)}>
                {brush
                  ? t('clipTriage.boardAssign', { name: brush.display_name, count })
                  : t('clipTriage.boardPickDiver', { count })}
              </button>
              {scope === 'pending'
                ? <button type="button" className="diver-board-ghost" disabled={busy} onClick={() => void run('skip', picked)}>
                    {t('clipTriage.boardSkip')}
                  </button>
                : <button type="button" className="diver-board-ghost" disabled={busy} onClick={() => void run('reset', picked)}>
                    {t('clipTriage.boardRestore')}
                  </button>}
              <button type="button" className="diver-board-ghost" disabled={busy} onClick={() => void run('reject', picked)}>
                {t('clipTriage.boardReject')}
              </button>
            </>
          )}
          {undo.length > 0 && count === 0 && (
            <button type="button" className="diver-board-ghost" disabled={busy} onClick={() => void run('reset', undo)}>
              <Undo2 size={15} aria-hidden /> {t('clipTriage.undo')} <span className="tabular-nums">{undo.length}</span>
            </button>
          )}
        </div>
      )}

      <dialog ref={dialog} className="diver-board-dialog" onClose={() => setClip(null)}
        onClick={(event) => { if (event.target === dialog.current) dialog.current?.close() }}>
        {clip && (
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
        )}
      </dialog>
    </div>
  )
}
