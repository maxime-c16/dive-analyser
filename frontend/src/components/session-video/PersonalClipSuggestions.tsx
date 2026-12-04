import { useEffect, useId, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Check, X } from 'lucide-react'
import {
  confirmPersonalClipSuggestion,
  listPersonalClipSuggestions,
  type PersonalClipPage,
} from '../../services/clipTriageApi'

export function PersonalClipSuggestions({
  firstPage, sessionId, onOpen, onConfirmed,
}: {
  firstPage: PersonalClipPage
  sessionId: number | null
  onOpen: () => void
  onConfirmed: (id: number, after: number) => void
}) {
  const { t } = useTranslation()
  const heading = useId()
  const dialog = useRef<HTMLDialogElement>(null)
  const scrollRequest = useRef<AbortController | null>(null)
  const mounted = useRef(false)
  const [page, setPage] = useState(firstPage)
  const [index, setIndex] = useState(0)
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState(false)
  const [error, setError] = useState('')
  const [stale, setStale] = useState(false)
  const item = page.items[index]

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      scrollRequest.current?.abort()
    }
  }, [])

  async function advance() {
    setError('')
    setStale(false)
    if (index + 1 < page.items.length || page.next_after == null) {
      setIndex(index + 1)
      return
    }

    const controller = new AbortController()
    scrollRequest.current = controller
    setBusy(true)
    try {
      const next = await listPersonalClipSuggestions(sessionId, page.next_after, controller.signal)
      if (!controller.signal.aborted) {
        setPage(next)
        setIndex(0)
      }
    } catch (reason) {
      if (!controller.signal.aborted) {
        if ((reason as { response?: { status?: number } })?.response?.status === 409) {
          const refreshed = await listPersonalClipSuggestions(sessionId, undefined, controller.signal).catch(() => null)
          if (controller.signal.aborted) return
          if (refreshed) {
            setPage(refreshed)
            setIndex(0)
          } else setError(t('clipTriage.loadError'))
        } else setError(t('clipTriage.loadError'))
      }
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  async function confirm() {
    if (!item || busy || stale) return
    setBusy(true)
    setError('')
    try {
      const saved = await confirmPersonalClipSuggestion(item)
      if (!mounted.current) return
      setPage({
        ...page,
        items: page.items.filter((candidate) => candidate.id !== saved.id),
        total: page.total - 1,
        remaining: page.remaining - 1,
      })
      dialog.current?.close()
      onConfirmed(saved.id, item.resume_after ?? saved.id)
    } catch (reason) {
      if (!mounted.current) return
      const status = (reason as { response?: { status?: number } })?.response?.status
      const changed = status === 404 || status === 409
      setStale(changed)
      setError(t(changed ? 'clipTriage.personalChanged' : 'clipTriage.personalError'))
    } finally {
      if (mounted.current) setBusy(false)
    }
  }

  return (
    <>
      {item && (
        <button type="button" className="triage-express-toggle triage-personal-open" onClick={() => {
          onOpen()
          dialog.current?.showModal()
          setOpen(true)
        }}>
          {t('clipTriage.personalTitle')} <span className="tabular-nums">{Math.max(page.remaining - index, 0)}</span>
        </button>
      )}
      <dialog ref={dialog} className="triage-personal-dialog" aria-labelledby={heading}
        onClose={() => setOpen(false)} onCancel={(event) => {
        if (busy) event.preventDefault()
      }}>
        <header className="triage-personal-heading">
          <h2 id={heading}>{t('clipTriage.personalTitle')}</h2>
          <button type="button" className="triage-mobile-icon-btn" onClick={() => dialog.current?.close()}
            disabled={busy} aria-label={t('clipTriage.personalClose')}>
            <X size={20} aria-hidden />
          </button>
        </header>
        {open && (item ? (
          <>
            {item.date && <time dateTime={item.date}>{item.date}</time>}
            <video key={item.id} src={item.preview_url} playsInline muted controls loop={item.start_s == null} autoPlay
              onLoadedMetadata={({ currentTarget }) => {
                if (item.start_s != null) currentTarget.currentTime = item.start_s
              }}
              onTimeUpdate={({ currentTarget }) => {
                if (item.start_s != null && item.end_s != null && currentTarget.currentTime >= item.end_s) {
                  currentTarget.currentTime = item.start_s
                }
              }}
              onError={() => {
                setStale(true)
                setError(t('clipTriage.unplayable'))
              }} />
            {error && <p role="alert">{error}</p>}
            <footer className="triage-personal-actions">
              <button type="button" className="triage-ctrl-btn" onClick={() => void advance()} disabled={busy}>
                {t('clipTriage.personalNext')}
              </button>
              <button type="button" className="triage-btn-keep" onClick={() => void confirm()} disabled={busy || stale}>
                <Check size={17} aria-hidden />
                {t('clipTriage.personalConfirm')}
              </button>
            </footer>
          </>
        ) : <p role="status">{t('clipTriage.personalDone')}</p>)}
      </dialog>
    </>
  )
}
