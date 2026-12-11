import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Download, CheckCheck, Pause, Play, RotateCcw } from 'lucide-react'
import ProgressMeter from './ProgressMeter'
import {
  batchDelayMs,
  claimedDownloadClips,
  saveDownloadBatch,
  startClipDownload,
  type DownloadClip,
  type DownloadQuality,
} from '../services/clipDownloads'
import { TransferMeter, TransferUnavailable, downloadToMemory } from '../services/transfers'

/** Two clips in flight keep the connection busy; touch devices take one at a time (memory). */
export const BATCH_CONCURRENCY = 2
/** Manual download links rendered per page (the automatic queue is not paged). */
export const LINK_PAGE = 50
const concurrency = () =>
  typeof window.matchMedia === 'function' && window.matchMedia('(pointer: coarse)').matches ? 1 : BATCH_CONCURRENCY

function pause(ms: number, signal: AbortSignal) {
  return new Promise<void>(resolve => {
    const finish = () => {
      clearTimeout(timer)
      signal.removeEventListener('abort', finish)
      resolve()
    }
    const timer = setTimeout(finish, ms)
    signal.addEventListener('abort', finish, { once: true })
  })
}

function clipForQuality(clip: DownloadClip, quality: DownloadQuality): DownloadClip {
  if (quality === 'light' && clip.light_url) {
    return { ...clip, url: clip.light_url }
  }
  return clip
}

type Progress = { done: number; handedOff: number; failed: number; fraction: number; eta: number | null; validUntil: number | null }
const initialProgress: Progress = { done: 0, handedOff: 0, failed: 0, fraction: 0, eta: null, validUntil: null }

/** Either one batch (saved then downloaded) or the clips one claim link accepted. */
type DownloadSource = { batchId: string; diverId: number | null; claimedAt?: undefined } | { diverId: number; claimedAt: string; batchId?: undefined }

export default function BatchDownload({ batchId, diverId, claimedAt }: DownloadSource) {
  const { t } = useTranslation()
  const [clips, setClips] = useState<DownloadClip[] | null>(null)
  const [error, setError] = useState(false)
  const [downloadError, setDownloadError] = useState(false)
  const [attempt, setAttempt] = useState(0)
  // The download queue covers every clip; only the manual links are paged.
  const [shownLinks, setShownLinks] = useState(LINK_PAGE)
  const [running, setRunning] = useState(false)
  const [paused, setPaused] = useState(false)
  const [quality, setQuality] = useState<DownloadQuality | null>(null)
  const [progress, setProgress] = useState(initialProgress)
  const operation = useRef<Promise<DownloadClip[]> | null>(null)
  const qualityRef = useRef<DownloadQuality>('original')
  // Clips not started yet; a paused clip returns to the front.
  const queueRef = useRef<number[]>([])
  const doneRef = useRef(0)
  const handedOffRef = useRef(0)
  // Clips whose file is unavailable (HTTP error): reported, retryable, never counted as downloaded.
  const failedRef = useRef(new Set<number>())
  // Browser-managed fallbacks share one schedule across workers (wave pacing).
  const fallbacksRef = useRef({ count: 0, nextAt: 0 })
  const controllerRef = useRef<AbortController | null>(null)
  const inFlight = useRef(new Map<number, { received: number; total: number | null }>())
  const meter = useRef(new TransferMeter())
  const sizes = useRef({ bytes: 0, count: 0 })

  const report = useCallback((items: DownloadClip[]) => {
    const total = items.length
    let partial = 0
    let remainingKnown = 0
    let knownInFlight = 0
    let unknownReceived = 0
    for (const entry of inFlight.current.values()) {
      if (entry.total) {
        partial += Math.min(1, entry.received / entry.total)
        remainingKnown += Math.max(0, entry.total - entry.received)
        knownInFlight++
      } else {
        unknownReceived += entry.received
      }
    }
    const known = sizes.current
    const average = known.count ? known.bytes / known.count : null
    const processed = doneRef.current + handedOffRef.current
    const settled = processed + failedRef.current.size
    const unknownCount = Math.max(0, total - settled - knownInFlight)
    const canEstimate = !handedOffRef.current && (!unknownCount || average != null)
    const remainingBytes = remainingKnown + Math.max(0, (average ?? 0) * unknownCount - unknownReceived)
    setProgress({
      done: doneRef.current,
      handedOff: handedOffRef.current,
      failed: failedRef.current.size,
      fraction: total ? Math.min(1, (processed + partial) / total) : 0,
      eta: canEstimate ? meter.current.eta(remainingBytes) : null,
      validUntil: handedOffRef.current ? null : meter.current.validUntil,
    })
  }, [])

  const stop = useCallback(() => {
    controllerRef.current?.abort()
    controllerRef.current = null
    // Clips cut off mid-file go back to the front of the queue right away.
    queueRef.current = [...new Set([...inFlight.current.keys(), ...queueRef.current])].sort((a, b) => a - b)
    inFlight.current.clear()
  }, [])

  const run = useCallback((items: DownloadClip[]) => {
    stop()
    const controller = new AbortController()
    controllerRef.current = controller
    const { signal } = controller
    meter.current = new TransferMeter()
    setRunning(true)
    setPaused(false)
    setDownloadError(false)
    report(items)

    const worker = async () => {
      while (!signal.aborted && queueRef.current.length) {
        const index = queueRef.current.shift()!
        const target = clipForQuality(items[index], qualityRef.current)
        inFlight.current.set(index, { received: 0, total: null })
        try {
          await downloadToMemory(target.url, target.name, signal, (state, chunk) => {
            if (signal.aborted) return
            inFlight.current.set(index, state)
            meter.current.add(chunk)
            report(items)
          })
          if (signal.aborted) return
          const bytes = inFlight.current.get(index)?.received
          if (bytes && target.url === clipForQuality(items[index], qualityRef.current).url) {
            sizes.current.bytes += bytes
            sizes.current.count++
          }
          doneRef.current += 1
        } catch (reason) {
          // Paused mid-file: stop() already queued this clip again.
          if (signal.aborted) return
          if (reason instanceof TransferUnavailable && reason.browserCanFetch) {
            // Storage the page cannot read (or a very large clip): the browser
            // fetches it, paced like the old waves so none is dropped.
            const schedule = fallbacksRef.current
            const slot = Math.max(Date.now(), schedule.nextAt)
            schedule.count += 1
            schedule.nextAt = slot + batchDelayMs(schedule.count)
            inFlight.current.set(index, { received: 0, total: null })
            report(items)
            if (slot > Date.now()) await pause(slot - Date.now(), signal)
            if (signal.aborted) return
            try {
              startClipDownload(target)
              handedOffRef.current += 1
            } catch {
              setDownloadError(true)
              failedRef.current.add(index)
            }
          } else {
            failedRef.current.add(index)
          }
        }
        if (signal.aborted) return
        inFlight.current.delete(index)
        report(items)
      }
    }

    void Promise.all(Array.from({ length: Math.min(concurrency(), items.length) }, worker)).then(() => {
      if (controllerRef.current !== controller) return
      controllerRef.current = null
      setRunning(false)
    })
  }, [report, stop])

  const begin = useCallback((items: DownloadClip[], chosen: DownloadQuality) => {
    stop()
    qualityRef.current = chosen
    setQuality(chosen)
    queueRef.current = items.map((_, index) => index)
    doneRef.current = 0
    handedOffRef.current = 0
    failedRef.current = new Set()
    fallbacksRef.current = { count: 0, nextAt: 0 }
    sizes.current = { bytes: 0, count: 0 }
    setProgress(initialProgress)
    run(items)
  }, [run, stop])

  useEffect(() => {
    let active = true
    setError(false)
    setDownloadError(false)
    if (diverId == null) { setError(true); return }
    // Share the request across StrictMode's effect replay, and stop transfers
    // on unmount so changing account/page cannot keep downloading in background.
    operation.current ??= claimedAt !== undefined ? claimedDownloadClips(diverId, claimedAt) : saveDownloadBatch(batchId!, diverId)
    operation.current.then(items => {
      if (!active) return
      setClips(items)
      // With a light copy available the user picks a quality before anything starts.
      if (!items.some(clip => clip.light_url)) begin(items, 'original')
    }).catch(() => { if (active) { operation.current = null; setError(true) } })
    return () => { active = false; stop() }
  }, [batchId, diverId, claimedAt, attempt, begin, stop])

  const hasLight = Boolean(clips?.some(clip => Boolean(clip.light_url)))
  const total = clips?.length ?? 0
  const finished = quality != null && !running && !paused && progress.done + progress.handedOff + progress.failed >= total

  // Only the clips that failed go again.
  const retryFailed = () => {
    if (!clips || !failedRef.current.size) return
    queueRef.current = [...failedRef.current].sort((a, b) => a - b)
    failedRef.current = new Set()
    report(clips)
    run(clips)
  }

  const togglePause = () => {
    if (!clips) return
    if (paused) {
      run(clips)
    } else {
      stop()
      setRunning(false)
      setPaused(true)
      report(clips)
    }
  }

  // Changing quality mid-batch applies to the clips not started yet.
  const chooseQuality = (next: DownloadQuality) => {
    if (!clips) return
    if (quality == null || finished) begin(clips, next)
    else {
      qualityRef.current = next
      sizes.current = { bytes: 0, count: 0 }
      setQuality(next)
      report(clips)
    }
  }

  const qualityChoice = hasLight && (
    <div className="inline-flex overflow-hidden rounded-lg border border-app text-xs font-semibold" role="group" aria-label={t('downloads.qualityLabel')}>
      {(['original', 'light'] as const).map(option => (
        <button
          key={option}
          type="button"
          aria-pressed={quality === option}
          onClick={() => quality !== option || finished ? chooseQuality(option) : undefined}
          className={`touch-target px-3 py-1.5 ${quality === option ? 'bg-app-accent text-black' : 'text-app-muted'}`}
        >
          {t(option === 'original' ? 'downloads.qualityOriginal' : 'downloads.qualityLight')}
        </button>
      ))}
    </div>
  )

  return <div className="app-panel mx-auto mt-8 max-w-xl p-6">
    {clips && <CheckCheck className="h-8 w-8 text-app-accent" aria-hidden />}
    <h1 className="mt-3 text-xl font-semibold">{t(error ? 'downloads.saveFailed' : clips ? 'downloads.saved' : 'downloads.saving')}</h1>
    {error ? <><p role="alert" className="mt-3">{t('downloads.saveError')}</p><button className="touch-target mt-3 border border-app px-4 py-2" onClick={() => setAttempt(value => value + 1)}>{t('downloads.tryAgain')}</button></> : clips && <>
      {quality == null ? (
        <p className="mt-2 text-sm text-app-muted">{t('downloads.chooseQuality', { count: total })}</p>
      ) : (
        <div className="mt-3">
          <ProgressMeter
            value={progress.fraction}
            label={progress.handedOff
              ? t('downloads.handled', { current: progress.done + progress.handedOff, total })
              : t('downloads.progress', { count: progress.done, total })}
            etaSeconds={running ? progress.eta : null}
            etaValidUntil={running ? progress.validUntil : null}
            status={paused ? t('progress.paused') : running && !progress.handedOff ? t('progress.estimating') : undefined}
          />
          {progress.handedOff > 0 && <p className="text-sm text-app-muted">
            {t('downloads.handedOff', { count: progress.handedOff })}
          </p>}
        </div>
      )}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        {qualityChoice}
        {quality != null && !finished && (
          <button
            type="button"
            onClick={togglePause}
            className="touch-target inline-flex items-center gap-1.5 rounded-lg border border-app px-3 py-1.5 text-xs font-semibold text-app-text"
          >
            {paused ? <Play className="h-3.5 w-3.5" aria-hidden /> : <Pause className="h-3.5 w-3.5" aria-hidden />}
            {t(paused ? 'downloads.resumeBatch' : 'downloads.pauseBatch')}
          </button>
        )}
        {total > 1 && finished && (
          <button
            type="button"
            onClick={() => begin(clips, quality ?? 'original')}
            className="touch-target inline-flex items-center gap-1.5 rounded-lg border border-app px-3 py-1.5 text-xs font-semibold text-app-text"
          >
            <RotateCcw className="h-3.5 w-3.5" aria-hidden />
            {t('downloads.restartBatch')}
          </button>
        )}
      </div>
      <p className="mt-3 text-sm text-app-muted">{t('downloads.batchHint')}</p>
      {downloadError && <p className="mt-3 text-sm" role="alert">{t('downloads.automaticError')}</p>}
      {finished && progress.failed > 0 && (
        <p className="mt-3 flex flex-wrap items-center gap-2 text-sm" role="alert">
          {t('downloads.someFailed', { count: progress.failed })}
          <button type="button" onClick={retryFailed} className="touch-target rounded-lg border border-app px-3 py-1.5 text-xs font-semibold text-app-text">
            {t('downloads.retryFailed')}
          </button>
        </p>
      )}
      <div className="mt-4 grid gap-2">{clips.slice(0, shownLinks).map(clip => {
        const target = clipForQuality(clip, quality ?? 'original')
        return <a key={clip.id} href={target.url} download={target.name} className="touch-target inline-flex items-center gap-2 border border-app px-3 py-2"><Download size={18} />{target.name}</a>
      })}</div>
      {clips.length > shownLinks && (
        <button
          type="button"
          onClick={() => setShownLinks(count => count + LINK_PAGE)}
          className="touch-target mt-2 w-full border border-app px-3 py-2 text-sm text-app-muted"
        >
          {t('downloads.moreLinks', { count: clips.length - shownLinks })}
        </button>
      )}
    </>}
    <Link to="/dives" className="touch-target mt-5 inline-block text-app-accent">{t('deposits.backToLibrary')}</Link>
  </div>
}
