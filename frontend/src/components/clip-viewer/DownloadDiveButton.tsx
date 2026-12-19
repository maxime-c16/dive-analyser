import { useEffect, useRef, useState } from 'react'
import { Download, X, Share2 } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { createPortal } from 'react-dom'
import { useModalOverlay } from '../../utils/overlays'
import { useSheetDrag } from './useSheetDrag'
import { clipDownloadUrl, startClipDownload } from '../../services/clipDownloads'
import { getDerivativePlaybackUrl, getMediaStatus } from '../../services/mediaApi'
import { isAppleTouchDevice } from '../../services/installApp'

/** Touch devices choose Photos vs file in the sheet; a mouse download starts on click. */
const coarsePointer = () => typeof window.matchMedia === 'function' && window.matchMedia('(pointer: coarse)').matches

export default function DownloadDiveButton({ id, videoUuid, reels = false }: { id: number; videoUuid?: string | null; reels?: boolean }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [started, setStarted] = useState(false)
  // A light copy is offered only once the server reports a ready one.
  const [hasLight, setHasLight] = useState(false)
  const lightLookup = useRef<Promise<boolean> | null>(null)
  const [file, setFile] = useState<File | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  const sheet = useRef<HTMLDivElement>(null)
  const backdrop = useRef<HTMLDivElement>(null)
  const preparing = useRef<AbortController | null>(null)
  const close = () => {
    preparing.current?.abort()
    preparing.current = null
    setBusy(false)
    setOpen(false)
    setStarted(false)
  }
  useModalOverlay(sheet, { enabled: open, layer: reels ? 71 : 70, extraRef: backdrop, onClose: close, returnFocus: () => trigger.current })
  const drag = useSheetDrag({ onClose: close })
  // Looked up on hover/focus, before the click decides between sheet and direct download.
  const checkLight = () => {
    if (!videoUuid || lightLookup.current) return
    lightLookup.current = getMediaStatus(videoUuid)
      .then(status => Boolean(getDerivativePlaybackUrl(status, 'light')))
      .catch(() => false)
    void lightLookup.current.then(setHasLight)
  }
  const clip = { id, name: `dive-${id}.mp4`, url: clipDownloadUrl(id) }
  const lightClip = { id, name: `dive-${id}.mp4`, url: clipDownloadUrl(id, 'light') }
  const supportsFiles = typeof navigator.canShare === 'function' && typeof navigator.share === 'function'
  // iPhone/iPad: a file download leaves the app for Safari's download page, so the
  // share sheet ("Save Video") is the only route offered unless it fails.
  const shareOnly = supportsFiles && isAppleTouchDevice()
  const showFileRows = !shareOnly || error
  const triggerDownload = (target: typeof clip) => {
    startClipDownload(target)
    setStarted(true)
  }
  const prepareFile = async () => {
    if (file || preparing.current) return
    const controller = new AbortController()
    preparing.current = controller
    setError(false)
    setBusy(true)
    try {
      const response = await fetch(`${clip.url}?for_share=true`, { credentials: 'same-origin', signal: controller.signal })
      if (!response.ok) throw new Error('Unavailable')
      const blob = await response.blob()
      if (!blob.type.startsWith('video/')) throw new Error('Unavailable')
      const suffix = blob.type.includes('quicktime') ? 'mov' : blob.type.includes('webm') ? 'webm' : 'mp4'
      const filename = /filename="(dive-[\w.-]+)"/.exec(response.headers.get('content-disposition') || '')?.[1]
      const prepared = new File([blob], filename || `dive-${id}.${suffix}`, { type: blob.type })
      if (!navigator.canShare({ files: [prepared] })) throw new Error('Unsupported')
      if (!controller.signal.aborted) setFile(prepared)
    } catch {
      if (!controller.signal.aborted) setError(true)
    } finally {
      if (preparing.current === controller) { preparing.current = null; setBusy(false) }
    }
  }
  // Sharing needs a fresh tap, so the file is fetched as soon as the sheet opens.
  useEffect(() => {
    if (open && shareOnly) void prepareFile()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, shareOnly])
  useEffect(() => () => preparing.current?.abort(), [])
  const shareFile = async () => {
    // Preparing the file is a separate tap so sharing retains activation.
    if (!file) { await prepareFile(); return }
    setError(false)
    try { await navigator.share({ files: [file] }) }
    catch (reason) { if (!(reason instanceof DOMException && reason.name === 'AbortError')) setError(true) }
  }
  return <>
    <button ref={trigger} type="button" aria-label={t('downloads.download')} onPointerEnter={checkLight} onFocus={checkLight} onClick={event => {
      const pointer = (event.nativeEvent as PointerEvent).pointerType
      const touch = pointer ? pointer === 'touch' || pointer === 'pen' : coarsePointer()
      checkLight()
      // Reels: the sheet's rows own the choice (file, Photos, light version).
      if (!touch && !hasLight && !reels && !shareOnly) triggerDownload(clip)
      setOpen(true)
    }}><Download size={25} /><span>{t('downloads.short')}</span></button>
    {open && reels && createPortal(<div ref={backdrop} className="clip-share-backdrop reels-more-backdrop" onClick={event => { if (event.target === event.currentTarget) close() }}>
      {/* Reels: the same grouped rows as the "more" sheet it replaces. */}
      <div ref={sheet} {...drag} className="clip-share-sheet is-reels reels-more-sheet reels-download-sheet" role="dialog" aria-modal="true" aria-label={t('downloads.download')} tabIndex={-1}>
        <div className="clip-share-sheet-handle" aria-hidden="true" />
        <button type="button" className="reels-sheet-close" aria-label={t('downloads.close')} onClick={close}><X size={20} /></button>
        <h2 className="reels-sheet-title">{t(started ? 'downloads.requested' : 'downloads.download')}</h2>
        {started && <p className="reels-sheet-hint">{t('downloads.deviceHint')}</p>}
        <div className="reels-sheet-card">
          {supportsFiles && <button className="reels-sheet-row" type="button" disabled={busy} onClick={() => void shareFile()}>
            <span className="reels-sheet-icon" aria-hidden="true"><Share2 size={24} /></span>
            <span className="reels-sheet-label">{t(busy ? 'downloads.preparing' : file ? 'downloads.photos' : 'downloads.preparePhotos')}</span>
          </button>}
          {showFileRows && <button className="reels-sheet-row" type="button" onClick={() => triggerDownload(clip)}>
            <span className="reels-sheet-icon" aria-hidden="true"><Download size={24} /></span>
            <span className="reels-sheet-label">{t(started ? 'downloads.retry' : 'downloads.downloadFile')}</span>
          </button>}
          {showFileRows && hasLight && <button className="reels-sheet-row" type="button" onClick={() => triggerDownload(lightClip)}>
            <span className="reels-sheet-icon" aria-hidden="true"><Download size={24} /></span>
            <span className="reels-sheet-label">{t('downloads.lightVersion')}</span>
          </button>}
        </div>
        {error && <p role="alert" className="reels-sheet-hint">{t('downloads.photosError')}</p>}
      </div>
    </div>, document.body)}
    {open && !reels && createPortal(<div ref={backdrop} className="clip-share-backdrop" onClick={event => { if (event.target === event.currentTarget) close() }}>
      <div ref={sheet} className="clip-share-sheet" role="dialog" aria-modal="true" aria-label={t('downloads.download')} tabIndex={-1}>
        <header className="clip-share-sheet-heading"><h2>{t(started ? 'downloads.requested' : 'downloads.download')}</h2><button type="button" className="clip-share-close" onClick={close} aria-label={t('downloads.close')}><X size={20} /></button></header>
        {started && <p className="clip-share-dm-hint">{t('downloads.deviceHint')}</p>}
        {supportsFiles && <button className="clip-share-copy" type="button" disabled={busy} onClick={() => void shareFile()}><Share2 size={22} />{t(busy ? 'downloads.preparing' : file ? 'downloads.photos' : 'downloads.preparePhotos')}</button>}
        {showFileRows && <button className="clip-share-copy" type="button" onClick={() => triggerDownload(clip)}><Download size={22} />{t(started ? 'downloads.retry' : 'downloads.downloadFile')}</button>}
        {showFileRows && hasLight && <button className="clip-share-copy" type="button" onClick={() => triggerDownload(lightClip)}><Download size={22} />{t('downloads.lightVersion')}</button>}
        {error && <p role="alert">{t('downloads.photosError')}</p>}
      </div>
    </div>, document.body)}
  </>
}
