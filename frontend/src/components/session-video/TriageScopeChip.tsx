import { useEffect, useId, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router-dom'
import { ChevronDown, MapPin, X } from 'lucide-react'
import type { ClipTriageSessionSummary } from '../../services/clipTriageApi'

export function formatSessionLabel(session: { title?: string | null; date?: string | null } | null, locale: string): string {
  if (!session) return ''
  if (session.title) return session.title
  if (!session.date) return ''
  const day = new Date(`${session.date}T12:00:00`)
  if (Number.isNaN(day.getTime())) return session.date
  return day.toLocaleDateString(locale, { day: 'numeric', month: 'short' })
}

/** One control for the triage scope: the current session (✕ widens to all) or all sessions. */
export function TriageScopeChip({
  sessionId, label, sessions, hasMore, loadingMore, onLoadMore, onSelect,
}: {
  sessionId: number | null
  label: string
  sessions: ClipTriageSessionSummary[]
  hasMore: boolean
  loadingMore: boolean
  onLoadMore: () => void
  onSelect: (sessionId: number | null) => void
}) {
  const { t, i18n } = useTranslation()
  const [open, setOpen] = useState(false)
  const root = useRef<HTMLDivElement>(null)
  const menuId = useId()

  useEffect(() => {
    if (!open) return
    const onPointer = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false)
    }
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation()
        setOpen(false)
      }
    }
    document.addEventListener('pointerdown', onPointer)
    document.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('pointerdown', onPointer)
      document.removeEventListener('keydown', onKey, true)
    }
  }, [open])

  const choose = (id: number | null) => {
    setOpen(false)
    onSelect(id)
  }

  return (
    <div ref={root} className="triage-scope" data-scoped={sessionId != null}>
      <button
        type="button"
        className="triage-scope-chip"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={menuId}
        aria-label={`${t('clipTriage.scopeMenu')}: ${sessionId != null ? label : t('clipTriage.allSessions')}`}
        onClick={() => setOpen((value) => !value)}
      >
        {sessionId != null && <MapPin size={13} aria-hidden />}
        <span className="truncate">{sessionId != null ? label : t('clipTriage.allSessions')}</span>
        {sessionId == null && <ChevronDown size={13} aria-hidden />}
      </button>
      {sessionId != null && (
        <button
          type="button"
          className="triage-scope-clear"
          aria-label={t('clipTriage.scopeClear')}
          title={t('clipTriage.scopeClear')}
          onClick={() => choose(null)}
        >
          <X size={13} aria-hidden />
        </button>
      )}
      {open && (
        <div id={menuId} role="menu" className="triage-scope-menu">
          {sessionId != null && (
            <Link role="menuitem" className="triage-scope-item triage-scope-link" to={`/sessions/shared/${sessionId}`}>
              {t('clipTriage.openSession')}
            </Link>
          )}
          <button
            type="button"
            role="menuitemradio"
            aria-checked={sessionId == null}
            className="triage-scope-item"
            onClick={() => choose(null)}
          >
            {t('clipTriage.allSessions')}
          </button>
          {sessions.map((session) => (
            <button
              key={session.session_id}
              type="button"
              role="menuitemradio"
              aria-checked={session.session_id === sessionId}
              className="triage-scope-item"
              onClick={() => choose(session.session_id)}
            >
              <span className="truncate">{formatSessionLabel(session, i18n.language)}</span>
              {(session.pending > 0 || session.incomplete > 0) && (
                <span className="triage-scope-counts tabular-nums">
                  {session.pending > 0 && <span className="text-app-accent">{session.pending}</span>}
                  {session.incomplete > 0 && <span className="text-amber-300">{session.incomplete}</span>}
                </span>
              )}
            </button>
          ))}
          {hasMore && (
            <button type="button" className="triage-scope-item text-app-muted" disabled={loadingMore} onClick={onLoadMore}>
              + {t('clipTriage.loadMoreSessions')}
            </button>
          )}
        </div>
      )}
    </div>
  )
}
