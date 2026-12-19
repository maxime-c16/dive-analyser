import { useState } from 'react'
import { ImageDown } from 'lucide-react'
import { useTranslation } from 'react-i18next'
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
  const [phase, setPhase] = useState<Phase>('idle')
  const [batch, setBatch] = useState<PreparedBatch | null>(null)
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null)
  const [error, setError] = useState<'notReady' | 'share' | null>(null)

  const prepare = async () => {
    setError(null)
    setPhase('preparing')
    try {
      const { clips } = await listPending(SHARE_MAX_FILES)
      const prepared = await prepareBatch(clips, fetch, (done, total) => setProgress({ done, total }))
      if (!prepared.files.length) {
        setError('notReady')
        setPhase('idle')
        return
      }
      setBatch(prepared)
      setPhase('ready')
    } catch {
      setError('share')
      setPhase('idle')
    } finally {
      setProgress(null)
    }
  }

  const share = async () => {
    if (!batch) return
    setPhase('sharing')
    try {
      await navigator.share({ files: batch.files })
    } catch (reason) {
      // Closing the sheet keeps the files ready for another try.
      if (reason instanceof DOMException && reason.name === 'AbortError') { setPhase('ready'); return }
      setError('share')
      setPhase('ready')
      return
    }
    setBatch(null)
    setPhase('idle')
    try {
      onState(await reportSaved(batch.ids))
    } catch {
      // The clips are in Photos; they may be offered again later.
    }
  }

  const count = Math.min(state.pending, SHARE_MAX_FILES)
  const ready = phase === 'ready' || phase === 'sharing'
  return (
    <div className={className}>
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
      {error === 'notReady' && <p role="status" className="mt-2 text-xs text-app-muted">{t('photosAutosave.notReady')}</p>}
      {error === 'share' && <p role="alert" className="mt-2 text-xs text-red-400">{t('photosAutosave.shareError')}</p>}
    </div>
  )
}
