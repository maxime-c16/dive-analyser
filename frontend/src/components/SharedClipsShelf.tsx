import { useEffect, useRef, useState } from 'react'
import { flushSync } from 'react-dom'
import { useTranslation } from 'react-i18next'
import { Check, Download } from 'lucide-react'
import { useAuth } from '../contexts/AuthContext'
import { listSharedClips, patchSharedClip, type ClipApparatus, type SharedClip } from '../services/clipTriageApi'
import { formatSessionLabel } from './session-video/TriageScopeChip'

const CODE_RE = /^(?:0[0-9]{2,3}|[1-4][01][0-9]{1,2}|5[1-4][0-9]{1,2}|6[0-5][0-9]{1,2})[ABCD]$/
const APPARATUS_ROWS: { platform_type: ClipApparatus; heights: string[] }[] = [
  { platform_type: 'springboard', heights: ['1m', '3m'] },
  { platform_type: 'platform', heights: ['1m', '3m', '5m', '7.5m', '10m'] },
]

type Draft = { code: string; apparatus: string }

function apparatusValue(clip: { platform_type: ClipApparatus | null; height: string | null }): string {
  return clip.platform_type && clip.height ? `${clip.platform_type}:${clip.height}` : ''
}

/**
 * Clips the coach sent before detailing them. Saving code and height moves the
 * clip into the diver's library; the next clip takes focus in the same tap so
 * the iPhone keyboard stays open.
 */
export default function SharedClipsShelf({ onAdded }: { onAdded?: () => void }) {
  const { user } = useAuth()
  const { t, i18n } = useTranslation()
  const enabled = user?.features?.shared_sessions === true
  const [items, setItems] = useState<SharedClip[]>([])
  const [drafts, setDrafts] = useState<Record<number, Draft>>({})
  const [failed, setFailed] = useState<Set<number>>(new Set())
  const [notice, setNotice] = useState('')
  // The next clip is usually from the same board: reuse the last height.
  const [lastApparatus, setLastApparatus] = useState('')
  const codeInputs = useRef(new Map<number, HTMLInputElement>())

  useEffect(() => {
    if (!enabled) {
      setItems([])
      return
    }
    const controller = new AbortController()
    listSharedClips(controller.signal)
      .then((page) => { if (!controller.signal.aborted) setItems(Array.isArray(page?.items) ? page.items : []) })
      .catch(() => {})
    return () => controller.abort()
  }, [enabled, user?.user_id])

  const draftFor = (clip: SharedClip): Draft => drafts[clip.id] ?? {
    code: clip.dive_code ?? '',
    apparatus: apparatusValue(clip) || lastApparatus,
  }

  const setDraft = (clip: SharedClip, patch: Partial<Draft>) => {
    setDrafts((prev) => ({ ...prev, [clip.id]: { ...draftFor(clip), ...patch } }))
    setFailed((prev) => {
      if (!prev.has(clip.id)) return prev
      const next = new Set(prev)
      next.delete(clip.id)
      return next
    })
  }

  const commit = (clip: SharedClip, draft: Draft) => {
    const code = draft.code.trim().toUpperCase()
    if (!CODE_RE.test(code) || !draft.apparatus) return
    const index = items.findIndex((item) => item.id === clip.id)
    const next = items[index + 1] ?? items[index - 1]
    // Remove and refocus inside the tap itself: iOS only keeps the keyboard
    // open when focus moves synchronously during the user gesture.
    flushSync(() => setItems((prev) => prev.filter((item) => item.id !== clip.id)))
    const nextInput = next ? codeInputs.current.get(next.id) : undefined
    if (nextInput) nextInput.focus()
    else (document.activeElement as HTMLElement | null)?.blur?.()
    setLastApparatus(draft.apparatus)

    const [platform_type, height] = draft.apparatus.split(':')
    patchSharedClip(clip.id, { dive_code: code, height, platform_type: platform_type as ClipApparatus })
      .then((saved) => {
        setNotice(t(saved.in_library ? 'clipTriage.sharedAdded' : 'clipTriage.sharedAddedSoon'))
        onAdded?.()
      })
      .catch(() => {
        // Put it back where it was, with what the diver typed.
        setItems((prev) => {
          if (prev.some((item) => item.id === clip.id)) return prev
          const copy = [...prev]
          copy.splice(Math.min(index, copy.length), 0, clip)
          return copy
        })
        setFailed((prev) => new Set(prev).add(clip.id))
        setNotice('')
      })
  }

  if (!items.length && !notice) return null
  return (
    <section className="shared-clips" aria-labelledby={items.length ? 'shared-clips-title' : undefined}>
      <header className="shared-clips-head">
        {items.length > 0 && (
          <>
            <h2 id="shared-clips-title">
              {t('clipTriage.sharedTitle')} <span className="tabular-nums text-app-accent">{items.length}</span>
            </h2>
            <p>{t('clipTriage.sharedHint')}</p>
          </>
        )}
        <p className="shared-clips-notice" role="status" aria-live="polite">{notice}</p>
      </header>
      {items.length > 0 && (
        <div className="shared-clips-row">
          {items.map((clip, index) => (
            <SharedClipCard
              key={clip.id}
              clip={clip}
              draft={draftFor(clip)}
              failed={failed.has(clip.id)}
              last={index === items.length - 1}
              sessionLabel={formatSessionLabel({ title: clip.session_title, date: clip.session_date }, i18n.language)}
              codeRef={(node) => {
                if (node) codeInputs.current.set(clip.id, node)
                else codeInputs.current.delete(clip.id)
              }}
              onChange={(patch) => setDraft(clip, patch)}
              onCommit={(draft) => commit(clip, draft)}
            />
          ))}
        </div>
      )}
    </section>
  )
}

function SharedClipCard({ clip, draft, failed, last, sessionLabel, codeRef, onChange, onCommit }: {
  clip: SharedClip
  draft: Draft
  failed: boolean
  last: boolean
  sessionLabel: string
  codeRef: (node: HTMLInputElement | null) => void
  onChange: (patch: Partial<Draft>) => void
  onCommit: (draft: Draft) => void
}) {
  const { t } = useTranslation()
  const [touched, setTouched] = useState(false)
  const cleanCode = draft.code.trim().toUpperCase()
  const codeValid = CODE_RE.test(cleanCode)
  const showCodeError = touched && cleanCode !== '' && !codeValid
  const needsHeight = touched && codeValid && !draft.apparatus

  return (
    <article className="shared-clip-card">
      <div className="shared-clip-media">
        {clip.preview_url ? (
          <video src={clip.preview_url} poster={clip.poster_url} controls loop muted playsInline preload="none" />
        ) : (
          <div className="shared-clip-placeholder">{t('clipTriage.sharedNoPreview')}</div>
        )}
      </div>
      <div className="shared-clip-meta">
        <span className="truncate font-semibold text-app-text">
          {[clip.diver_name, clip.sync_partner_name].filter(Boolean).join(' + ')}
        </span>
        <span className="text-xs text-app-muted">{sessionLabel}</span>
      </div>
      <form
        className="shared-clip-form"
        onSubmit={(event) => {
          event.preventDefault()
          setTouched(true)
          onCommit(draft)
        }}
      >
        <div className="shared-clip-code-row">
          <input
            ref={codeRef}
            className="app-input shared-clip-code font-mono"
            value={draft.code}
            maxLength={5}
            inputMode="text"
            autoCapitalize="characters"
            autoComplete="off"
            autoCorrect="off"
            spellCheck={false}
            enterKeyHint={last ? 'done' : 'next'}
            placeholder={t('clipTriage.sharedCodePlaceholder')}
            aria-label={t('clipTriage.sharedCodePlaceholder')}
            aria-invalid={showCodeError}
            onChange={(event) => onChange({ code: event.target.value.toUpperCase() })}
            onBlur={() => setTouched(true)}
          />
          <button
            type="submit"
            className="shared-clip-save"
            disabled={!codeValid || !draft.apparatus}
            aria-label={t('clipTriage.sharedSave')}
            title={t('clipTriage.sharedSave')}
          >
            <Check size={18} strokeWidth={2.5} aria-hidden />
          </button>
          <a className="shared-clip-download" href={clip.download_url} download aria-label={t('clipTriage.downloadClip')} title={t('clipTriage.downloadClip')}>
            <Download size={15} aria-hidden />
          </a>
        </div>
        <div className="shared-clip-heights" role="group" aria-label={t('clipTriage.sharedHeightPlaceholder')} data-missing={needsHeight || undefined}>
          {APPARATUS_ROWS.map((row) => (
            <div key={row.platform_type} className="shared-clip-height-row">
              <span>{t(row.platform_type === 'springboard' ? 'clipTriage.springboard' : 'clipTriage.platform')}</span>
              {row.heights.map((height) => {
                const value = `${row.platform_type}:${height}`
                return (
                  <button
                    key={value}
                    type="button"
                    className="shared-clip-height"
                    aria-pressed={draft.apparatus === value}
                    aria-label={`${t(row.platform_type === 'springboard' ? 'clipTriage.springboard' : 'clipTriage.platform')} ${height}`}
                    // Keep focus (and the iPhone keyboard) on the code field.
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => {
                      onChange({ apparatus: value })
                      setTouched(true)
                      if (codeValid) onCommit({ code: draft.code, apparatus: value })
                    }}
                  >
                    {height.replace('m', '')}
                  </button>
                )
              })}
            </div>
          ))}
        </div>
      </form>
      {failed && <p role="alert" className="text-xs text-red-300">{t('clipTriage.saveError')}</p>}
    </article>
  )
}
