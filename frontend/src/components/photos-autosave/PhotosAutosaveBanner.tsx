import { useEffect, useState } from 'react'
import { X } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import PhotosSaveButton from './PhotosSaveButton'
import { canShareFiles, getAutosave, shortcutActive, type AutosaveState } from '../../services/photosAutosave'

const HIDDEN_KEY = 'dive-analyser:photos-autosave:hidden'

function hiddenForSession() {
  try { return sessionStorage.getItem(HIDDEN_KEY) === '1' } catch { return false }
}

/** Library banner while "save my dives to Photos" has clips waiting. */
export default function PhotosAutosaveBanner() {
  const { t } = useTranslation()
  const [state, setState] = useState<AutosaveState | null>(null)
  const [hidden, setHidden] = useState(hiddenForSession)

  useEffect(() => {
    if (hidden || !canShareFiles()) return
    let live = true
    getAutosave().then(next => { if (live) setState(next) }).catch(() => {})
    return () => { live = false }
  }, [hidden])

  if (hidden || !state?.enabled || !state.pending || shortcutActive(state)) return null
  const hide = () => {
    try { sessionStorage.setItem(HIDDEN_KEY, '1') } catch { /* Hidden until reload. */ }
    setHidden(true)
  }
  return (
    <section aria-label={t('photosAutosave.title')} className="mt-3 border border-app-accent bg-app-panel px-4 py-3">
      <div className="flex items-center gap-3">
        <span className="min-w-0 flex-1 text-sm font-medium text-app-text">{t('photosAutosave.banner', { count: state.pending })}</span>
        <button type="button" onClick={hide} aria-label={t('photosAutosave.later')}
          className="touch-target -mr-2 inline-flex shrink-0 items-center justify-center rounded-md px-2 text-app-muted hover:text-app-text">
          <X className="h-4 w-4" aria-hidden />
        </button>
      </div>
      <PhotosSaveButton className="mt-2" state={state} onState={setState} />
    </section>
  )
}
