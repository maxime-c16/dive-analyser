import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../../services/api'
import { SessionDownloadBusy, prepareSessionDownload, startSessionDownload, type SessionVideoInfo, type SharedTrainingSession } from '../../services/sessionVideosApi'
import { TransferMeter, TransferUnavailable, canStreamToDisk, downloadToFolder, pickDownloadFolder } from '../../services/transfers'
import { startBrowserDownload } from '../../services/clipDownloads'

/** Bytes written so far when the batch streams to a folder (Chromium); null otherwise. */
export type DownloadBytes = { received: number; total: number; etaSeconds: number | null; validUntil: number }
type Download = { kind: 'file'; id: number } | { kind: 'batch'; requested: number; bytes: DownloadBytes | null; browser: boolean }
type DownloadResult = { kind: 'saved' | 'browser' | 'mixed'; fileId?: number }

function waitForNextDownload(signal: AbortSignal, delay = 1000) {
  if (signal.aborted) return Promise.resolve()
  return new Promise<void>(resolve => {
    const finish = () => {
      clearTimeout(timer)
      signal.removeEventListener('abort', finish)
      resolve()
    }
    const timer = setTimeout(finish, delay)
    signal.addEventListener('abort', finish, { once: true })
  })
}

export function useSessionDownloads(pageUrl: string, videos: SessionVideoInfo[], next: number | null | undefined, total: number, totalBytes = 0) {
  const active = useRef<AbortController | null>(null)
  // A batch is resumable until every request has been handed to the browser.
  // A later, deliberate "Download all" starts a fresh batch.
  // A number is the bytes written to a folder. A browser handoff is unobservable.
  const sent = useRef<Map<number, number | null> | null>(null)
  const [requestedCount, setRequestedCount] = useState(0)
  const [download, setDownload] = useState<Download | null>(null)
  const [failed, setFailed] = useState<Set<number>>(() => new Set())
  const [result, setResult] = useState<DownloadResult | null>(null)

  useEffect(() => () => active.current?.abort(), [])
  const stop = useCallback(() => {
    active.current?.abort()
    active.current = null
    setDownload(null)
  }, [])
  const reset = useCallback(() => {
    stop()
    sent.current = null
    setRequestedCount(0)
    setFailed(new Set())
    setResult(null)
  }, [stop])

  async function start(item: SessionVideoInfo | undefined, onError: (failure?: number | 'busy') => void) {
    if (active.current) return
    const controller = new AbortController()
    const { signal } = controller
    active.current = controller
    setResult(null)
    // Chromium can write a whole training to a chosen folder, so the page sees
    // every byte (progress + time left). The picker needs this click's activation.
    const destination = !item && canStreamToDisk() ? await pickDownloadFolder() : null
    if (signal.aborted) return
    if (destination === 'cancelled') {
      active.current = null
      return
    }
    const folder = destination
    const batch = item ? sent.current : (sent.current ??= new Map<number, number | null>())
    const meter = new TransferMeter()
    let hasBrowserHandoff = false
    let written = 0
    for (const previous of batch?.values() ?? []) {
      if (previous == null) hasBrowserHandoff = true
      else written += previous
    }
    const reportBatch = () => {
      const browser = !folder || hasBrowserHandoff
      const bytes = !browser && totalBytes > 0
        ? { received: written, total: totalBytes, etaSeconds: meter.eta(totalBytes - written), validUntil: meter.validUntil }
        : null
      setDownload({ kind: 'batch', requested: batch?.size ?? 0, bytes, browser })
    }
    if (item) setDownload({ kind: 'file', id: item.id })
    else reportBatch()

    async function transfer(file: SessionVideoInfo) {
      if (!folder) {
        await startSessionDownload(file.id, signal)
        return null
      }
      const url = await prepareSessionDownload(file.id, signal)
      let fileBytes = 0
      try {
        await downloadToFolder(folder, url, file.filename, signal, (_state, chunk) => {
          if (signal.aborted) return
          fileBytes += chunk
          written += chunk
          meter.add(chunk)
          reportBatch()
        })
        return fileBytes
      } catch (error) {
        written -= fileBytes  // a retried file starts over
        // Storage this origin cannot read: the browser downloads it instead.
        if (error instanceof TransferUnavailable && error.browserCanFetch && fileBytes === 0 && !signal.aborted) {
          startBrowserDownload(url)
          return null
        }
        throw error
      }
    }

    async function attempt(file: SessionVideoInfo) {
      try {
        return await transfer(file)
      } catch (error) {
        if (item || !(error instanceof SessionDownloadBusy)) throw error
        await waitForNextDownload(signal, error.retryAfterMs)
        return transfer(file)
      }
    }

    async function request(file: SessionVideoInfo) {
      const id = file.id
      let failure: 'busy' | 'failed' | undefined
      let received: number | null = null
      try {
        received = await attempt(file)
      } catch (error) {
        failure = error instanceof SessionDownloadBusy ? 'busy' : 'failed'
      }
      if (signal.aborted) return failure
      if (!failure && batch) {
        batch.set(id, received)
        if (received == null) hasBrowserHandoff = true
        setRequestedCount(batch.size)
      }
      setFailed(current => {
        const updated = new Set(current)
        if (failure) updated.add(id)
        else updated.delete(id)
        return updated
      })
      return failure
    }

    try {
      if (item) {
        const failure = await request(item)
        if (signal.aborted) return
        if (failure) onError(failure === 'busy' ? 'busy' : undefined)
        else {
          setResult({ kind: 'browser', fileId: item.id })
          if (batch && batch.size === total) {
            sent.current = null
            setRequestedCount(0)
          }
        }
        return
      }
      if (!batch) return
      const seen = new Set<number>()
      let failures = 0
      let page = videos
      let cursor = next
      while (!signal.aborted) {
        for (const file of page) {
          if (signal.aborted) return
          if (batch.has(file.id) || seen.has(file.id)) continue
          if (seen.size) await waitForNextDownload(signal)
          if (signal.aborted) return
          if (await request(file)) failures++
          if (signal.aborted) return
          seen.add(file.id)
          reportBatch()
        }
        if (cursor == null || signal.aborted) break
        const { data } = await api.get<SharedTrainingSession>(pageUrl, { params: { after: cursor }, signal })
        if (data.next_video_id != null && data.next_video_id <= cursor) throw new Error('Nonadvancing recording page')
        page = data.videos
        cursor = data.next_video_id
      }
      if (signal.aborted) return
      if (failures) onError(failures)
      else {
        setResult({ kind: hasBrowserHandoff ? written > 0 ? 'mixed' : 'browser' : 'saved' })
        sent.current = null
        setRequestedCount(0)
      }
    } catch {
      if (!signal.aborted) onError()
    } finally {
      if (active.current === controller) {
        active.current = null
        if (!signal.aborted) setDownload(null)
      }
    }
  }

  return { download, failed, requestedCount, reset, result, start, stop }
}
