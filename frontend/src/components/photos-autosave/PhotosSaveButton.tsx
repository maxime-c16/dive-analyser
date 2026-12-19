import { useEffect, useRef, useState } from 'react'
import { ImageDown, X } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { useAuth } from '../../contexts/AuthContext'
import {
  SHARE_MAX_FILES,
  listPending,
  prepareBatch,
  reportSaved,
  type AutosaveState,
  type PreparedBatch,
} from '../../services/photosAutosave'

type Phase = 'idle' | 'preparing' | 'ready' | 'sharing'

const base = 'inline-flex min-h-11 w-full items-center justify-center gap-2 px-4 text-sm disabled:opacity-60 sm:w-auto'
const primary = `app-btn-primary ${base}`
const secondary = `app-btn-secondary ${base}`

/**
 * Two taps, like the single-clip download: preparing the files uses up the
 * tap's permission, so opening the share sheet needs its own tap.
 */
export default function PhotosSaveButton({ state, onState, className = '' }: {
  state: AutosaveState
  onState: (state: AutosaveState) => void
  className?: string
}) {
  const { t } = useTranslation()
  const account = useAuth().user?.user_id
  const [phase, setPhase] = useState<Phase>('idle')
  const [batch, setBatch] = useState<PreparedBatch | null>(null)
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null)
  const [error, setError] = useState<'notReady' | 'share' | 'shareFailed' | 'network' | null>(null)
  const aborter = useRef<AbortController | null>(null)

  // Leaving the page stops any download still running.
  useEffect(() => () => aborter.current?.abort(), [])

  const prepare = async () => {
    const controller = new AbortController()
    aborter.current = controller
    setError(null)
    setPhase('preparing')
    try {
      const { clips } = await listPending(SHARE_MAX_FILES, account)
      const prepared = await prepareBatch(clips, fetch, (done, total) => {
        if (!controller.signal.aborted) setProgress({ done, total })
      }, controller.signal)
      if (controller.signal.aborted) return
      if (!prepared.files.length) {
        setError('notReady')
        setPhase('idle')
        return
      }
      setBatch(prepared)
      setPhase('ready')
    } catch (reason) {
      if (controller.signal.aborted) return
      setError(reason instanceof Error && reason.message === 'unsupported' ? 'share' : 'network')
      setPhase('idle')
    } finally {
      if (aborter.current === controller) aborter.current = null
      if (!controller.signal.aborted) setProgress(null)
    }
  }

  // Stops the downloads, or drops the prepared files; nothing is marked saved.
  const cancel = () => {
    aborter.current?.abort()
    aborter.current = null
    setBatch(null)
    setProgress(null)
    setError(null)
    setPhase('idle')
  }

  const share = async () => {
    if (!batch) return
    setPhase('sharing')
    try {
      await navigator.share({ files: batch.files })
    } catch (reason) {
      // Closing the sheet keeps the files ready for another try.
      if (reason instanceof DOMException && reason.name === 'AbortError') { setPhase('ready'); return }
      setError('shareFailed')
      setPhase('ready')
      return
    }
    setBatch(null)
    setPhase('idle')
    try {
      onState(await reportSaved(batch.ids, account))
    } catch {
      // The clips are in Photos; the confirmation is kept and sent next time.
      onState({ ...state, pending: Math.max(0, state.pending - batch.ids.length) })
    }
  }

  const count = Math.min(state.pending, SHARE_MAX_FILES)
  const ready = phase === 'ready' || phase === 'sharing'
  return (
    <div className={className}>
      <div className="flex flex-col gap-2 sm:flex-row">
        {ready ? (
          <button type="button" className={primary} disabled={phase === 'sharing'} onClick={() => void share()}>
            <ImageDown className="h-4 w-4 shrink-0" aria-hidden />
            {t('photosAutosave.save', { count: batch?.files.length ?? 0 })}
          </button>
        ) : (
          <button type="button" className={primary} disabled={phase === 'preparing' || !count} onClick={() => void prepare()}>
            <ImageDown className="h-4 w-4 shrink-0" aria-hidden />
            {phase === 'preparing'
              ? (progress?.total ? t('photosAutosave.preparingProgress', { done: progress.done, total: progress.total }) : t('photosAutosave.preparing'))
              : t('photosAutosave.prepare', { count })}
          </button>
        )}
        {(phase === 'preparing' || phase === 'ready') && (
          <button type="button" className={secondary} onClick={cancel}>
            <X className="h-4 w-4 shrink-0" aria-hidden />
            {t('photosAutosave.cancel')}
          </button>
        )}
      </div>
      {error === 'notReady' && <p role="status" className="mt-2 text-xs text-app-muted">{t('photosAutosave.notReady')}</p>}
      {error === 'share' && <p role="alert" className="mt-2 text-xs text-red-400">{t('photosAutosave.shareError')}</p>}
      {error === 'shareFailed' && <p role="alert" className="mt-2 text-xs text-red-400">{t('photosAutosave.shareFailed')}</p>}
      {error === 'network' && <p role="alert" className="mt-2 text-xs text-red-400">{t('photosAutosave.prepareError')}</p>}
    </div>
  )
}
