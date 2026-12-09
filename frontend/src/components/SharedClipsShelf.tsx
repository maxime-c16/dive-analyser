import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Check, Download } from 'lucide-react'
import { useAuth } from '../contexts/AuthContext'
import { listSharedClips, patchSharedClip, type ClipApparatus, type SharedClip } from '../services/clipTriageApi'
import { formatSessionLabel } from './session-video/TriageScopeChip'

const CODE_RE = /^(?:0[0-9]{2,3}|[1-4][01][0-9]{1,2}|5[1-4][0-9]{1,2}|6[0-5][0-9]{1,2})[ABCD]$/
const APPARATUS_OPTIONS: { platform_type: ClipApparatus; height: string }[] = [
  { platform_type: 'springboard', height: '1m' },
  { platform_type: 'springboard', height: '3m' },
  { platform_type: 'platform', height: '1m' },
  { platform_type: 'platform', height: '3m' },
  { platform_type: 'platform', height: '5m' },
  { platform_type: 'platform', height: '7.5m' },
  { platform_type: 'platform', height: '10m' },
]

function apparatusValue(clip: { platform_type: ClipApparatus | null; height: string | null }): string {
  return clip.platform_type && clip.height ? `${clip.platform_type}:${clip.height}` : ''
}

/** Clips the coach sent before detailing them: the diver adds code and height, the coach the rating. */
export default function SharedClipsShelf() {
  const { user } = useAuth()
  const { t, i18n } = useTranslation()
  const enabled = user?.features?.shared_sessions === true
  const [items, setItems] = useState<SharedClip[]>([])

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

  if (!items.length) return null
  return (
    <section className="shared-clips" aria-labelledby="shared-clips-title">
      <header className="shared-clips-head">
        <h2 id="shared-clips-title">
          {t('clipTriage.sharedTitle')} <span className="tabular-nums text-app-accent">{items.length}</span>
        </h2>
        <p>{t('clipTriage.sharedHint')}</p>
      </header>
      <div className="shared-clips-row">
        {items.map((clip) => (
          <SharedClipCard
            key={clip.id}
            clip={clip}
            sessionLabel={formatSessionLabel({ title: clip.session_title, date: clip.session_date }, i18n.language)}
            onSaved={(next) => setItems((prev) => prev.map((item) => (item.id === next.id ? next : item)))}
          />
        ))}
      </div>
    </section>
  )
}

function SharedClipCard({ clip, sessionLabel, onSaved }: {
  clip: SharedClip
  sessionLabel: string
  onSaved: (clip: SharedClip) => void
}) {
  const { t } = useTranslation()
  const [code, setCode] = useState(clip.dive_code ?? '')
  const [apparatus, setApparatus] = useState(apparatusValue(clip))
  const [state, setState] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle')
  const cleanCode = code.trim().toUpperCase()
  const codeValid = cleanCode === '' || CODE_RE.test(cleanCode)
  const dirty = cleanCode !== (clip.dive_code ?? '') || apparatus !== apparatusValue(clip)

  const save = async () => {
    if (!codeValid || !dirty) return
    const [platform_type, height] = apparatus ? apparatus.split(':') : [null, null]
    setState('saving')
    try {
      const next = await patchSharedClip(clip.id, {
        dive_code: cleanCode || null,
        height: height || null,
        platform_type: (platform_type as ClipApparatus | null) || null,
      })
      onSaved(next)
      setState('saved')
    } catch {
      setState('error')
    }
  }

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
      {clip.waiting_for === 'rating' && !dirty && (
        <span className="shared-clip-status">{t('clipTriage.sharedWaitingRating')}</span>
      )}
      <form
        className="shared-clip-form"
        onSubmit={(event) => {
          event.preventDefault()
          void save()
        }}
      >
        <input
          className="app-input shared-clip-code font-mono"
          value={code}
          maxLength={5}
          inputMode="text"
          autoCapitalize="characters"
          placeholder={t('clipTriage.sharedCodePlaceholder')}
          aria-label={t('clipTriage.codeAndHeight')}
          aria-invalid={!codeValid}
          onChange={(event) => {
            setCode(event.target.value.toUpperCase())
            setState('idle')
          }}
        />
        <select
          className="app-input shared-clip-apparatus"
          value={apparatus}
          aria-label={t('clipTriage.apparatusShort')}
          onChange={(event) => {
            setApparatus(event.target.value)
            setState('idle')
          }}
        >
          <option value="">{t('clipTriage.sharedHeightPlaceholder')}</option>
          {APPARATUS_OPTIONS.map((option) => (
            <option key={apparatusValue(option)} value={apparatusValue(option)}>
              {option.height} {t(option.platform_type === 'springboard' ? 'clipTriage.springboard' : 'clipTriage.platform')}
            </option>
          ))}
        </select>
        <button type="submit" className="shared-clip-save" disabled={!dirty || !codeValid || state === 'saving'}>
          {state === 'saved' && !dirty ? <><Check size={14} aria-hidden /> {t('clipTriage.sharedSaved')}</> : t('clipTriage.sharedSave')}
        </button>
        <a className="shared-clip-download" href={clip.download_url} download aria-label={t('clipTriage.downloadClip')} title={t('clipTriage.downloadClip')}>
          <Download size={15} aria-hidden />
        </a>
      </form>
      {state === 'error' && <p role="alert" className="text-xs text-red-300">{t('clipTriage.saveError')}</p>}
    </article>
  )
}
