import { useEffect, useState } from 'react'
import { ImageDown, X } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { useAuth } from '../../contexts/AuthContext'
import PhotosSaveButton from './PhotosSaveButton'
import { canShareFiles, getAutosave, shortcutActive, type AutosaveState } from '../../services/photosAutosave'

const HIDDEN_KEY = 'dive-analyser:photos-autosave:hidden'

function hiddenForSession() {
  try { return sessionStorage.getItem(HIDDEN_KEY) === '1' } catch { return false }
}

/** Library card while "save my dives to Photos" has clips waiting. */
export default function PhotosAutosaveBanner() {
  const { t } = useTranslation()
  const account = useAuth().user?.user_id
  const [state, setState] = useState<AutosaveState | null>(null)
  const [hidden, setHidden] = useState(hiddenForSession)

  useEffect(() => {
    if (hidden || !canShareFiles()) return
    let live = true
    getAutosave(account).then(next => { if (live) setState(next) }).catch(() => {})
    return () => { live = false }
  }, [hidden, account])

  if (hidden || !state?.enabled || !state.pending || shortcutActive(state)) return null
  const hide = () => {
    try { sessionStorage.setItem(HIDDEN_KEY, '1') } catch { /* Hidden until reload. */ }
    setHidden(true)
  }
  return (
    <section aria-labelledby="photos-autosave-banner-title" className="mt-3 rounded-xl border border-app bg-app-panel p-4">
      <div className="flex items-center gap-3">
        <span className="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-app-accent-soft text-app-accent" aria-hidden>
          <ImageDown className="h-5 w-5" />
        </span>
        <div className="min-w-0 flex-1">
          <h2 id="photos-autosave-banner-title" className="text-sm font-semibold leading-5 text-app-text">
            {t('photosAutosave.bannerTitle', { count: state.pending })}
          </h2>
          <p className="text-xs leading-5 text-app-muted">{t('photosAutosave.bannerHint')}</p>
        </div>
        <button type="button" onClick={hide} aria-label={t('photosAutosave.later')}
          className="touch-target -mr-2 inline-flex shrink-0 items-center justify-center rounded-lg text-app-muted hover:text-app-text">
          <X className="h-4 w-4" aria-hidden />
        </button>
      </div>
      <PhotosSaveButton className="mt-3" state={state} onState={setState} />
    </section>
  )
}
