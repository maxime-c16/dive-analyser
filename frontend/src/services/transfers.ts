/**
 * Downloads the page can measure: bytes read through fetch streams, so a
 * progress bar and time remaining reflect what has actually arrived.
 *
 * Small files (clips) are read into memory and saved through an object URL.
 * Large files (session recordings) stream straight to disk where the browser
 * offers a file picker (Chromium); elsewhere callers keep the browser's own
 * download manager, which the page cannot observe.
 */

export type TransferProgress = { received: number; total: number | null }

/**
 * The page cannot read this transfer. `status` 0 means the storage refused the
 * page (network/CORS) or the file is too big to hold in memory: the browser's
 * own download still works. An HTTP status means the file itself is unavailable.
 */
export class TransferUnavailable extends Error {
  constructor(message: string, readonly status = 0) {
    super(message)
  }

  get browserCanFetch() {
    return this.status === 0
  }
}

/** Larger clips go through the browser's download manager instead of memory. */
export const MAX_IN_MEMORY_BYTES = 80 * 1024 * 1024
const MAX_SAVED_BYTES = 2 * MAX_IN_MEMORY_BYTES
let savedBytes = 0

/** Sliding-window speed so one slow chunk does not swing the estimate. */
export class TransferMeter {
  private samples: Array<{ at: number; bytes: number }> = []
  private bytes = 0
  private lastActivity: number

  constructor(private readonly windowMs = 8000, private readonly now = () => performance.now()) {
    this.lastActivity = now()
  }

  get validUntil() {
    return Math.ceil(this.lastActivity / 1000) * 1000 + 15_000
  }

  add(bytes: number) {
    if (!bytes && this.samples.length) return
    this.bytes += bytes
    const at = this.now()
    this.lastActivity = at
    const sample = { at, bytes: this.bytes }
    const last = this.samples[this.samples.length - 1]
    // Keep at most four samples per second, even on a fast local connection.
    if (last && Math.floor(last.at / 250) === Math.floor(at / 250)) {
      this.samples[this.samples.length - 1] = sample
    } else {
      this.samples.push(sample)
    }
    while (this.samples.length > 1 && at - this.samples[0].at > this.windowMs) this.samples.shift()
  }

  /** Bytes per second over the window; null until there is a measurable interval. */
  speed(): number | null {
    if (this.samples.length < 2 || this.now() >= this.validUntil) return null
    const first = this.samples[0]
    const last = this.samples[this.samples.length - 1]
    const seconds = (last.at - first.at) / 1000
    if (seconds < 0.5) return null
    return (last.bytes - first.bytes) / seconds
  }

  eta(remainingBytes: number): number | null {
    const speed = this.speed()
    if (!speed || speed <= 0 || remainingBytes <= 0) return null
    return Math.max(1, Math.round(remainingBytes / speed))
  }
}

async function openTransfer(url: string, signal: AbortSignal): Promise<Response> {
  let response: Response
  try {
    // Same-origin route that redirects to a signed storage URL; the storage
    // CORS rule allows this origin, so the bytes stay observable.
    response = await fetch(url, { credentials: 'same-origin', signal })
  } catch (error) {
    if (signal.aborted) throw error
    throw new TransferUnavailable('Transfer unavailable')
  }
  if (!response.ok || !response.body) {
    void response.body?.cancel().catch(() => {})
    throw new TransferUnavailable(`Transfer failed: ${response.status}`, response.status || 0)
  }
  return response
}

async function pump(
  response: Response,
  signal: AbortSignal,
  onProgress: (progress: TransferProgress, chunkBytes: number) => void,
  write: (chunk: Uint8Array) => Promise<void> | void,
): Promise<number> {
  const header = Number(response.headers.get('content-length'))
  const total = Number.isFinite(header) && header > 0 ? header : null
  const reader = response.body!.getReader()
  let received = 0
  try {
    signal.throwIfAborted()
    onProgress({ received, total }, 0)
    for (;;) {
      signal.throwIfAborted()
      const { done, value } = await reader.read()
      signal.throwIfAborted()
      if (done) break
      await write(value)
      signal.throwIfAborted()
      received += value.byteLength
      onProgress({ received, total }, value.byteLength)
    }
  } catch (error) {
    void reader.cancel().catch(() => {})
    throw error
  } finally {
    reader.releaseLock()
  }
  return received
}

const VIDEO_EXTENSIONS: Readonly<Record<string, string>> = {
  'video/mp4': 'mp4',
  'video/quicktime': 'mov',
  'video/webm': 'webm',
  'video/x-m4v': 'm4v',
}

function attachmentName(response: Response, proposedName: string): string | null {
  const disposition = response.headers.get('content-disposition') ?? ''
  const name = /(?:^|;)\s*filename="([\w.-]+\.(?:mp4|mov|webm|m4v))"/i.exec(disposition)?.[1]
  if (name) return name
  // CORS may hide the attachment header while still exposing Content-Type.
  const type = response.headers.get('content-type')?.split(';', 1)[0].trim().toLowerCase()
  const extension = type && VIDEO_EXTENSIONS[type]
  return extension ? `${proposedName.replace(/\.[^.]+$/, '')}.${extension}` : null
}

/** Fetch a small file with byte progress and hand it to the browser as a saved file. */
export async function downloadToMemory(
  url: string,
  filename: string,
  signal: AbortSignal,
  onProgress: (progress: TransferProgress, chunkBytes: number) => void,
): Promise<void> {
  const response = await openTransfer(url, signal)
  const size = Number(response.headers.get('content-length'))
  if (Number.isFinite(size) && size > MAX_IN_MEMORY_BYTES) {
    void response.body?.cancel().catch(() => {})
    throw new TransferUnavailable('Too large to hold in memory')
  }
  const savedName = attachmentName(response, filename)
  if (savedName == null) {
    void response.body?.cancel().catch(() => {})
    throw new TransferUnavailable('Attachment filename and video type are unavailable')
  }
  const chunks: Uint8Array[] = []
  let buffered = 0
  await pump(response, signal, onProgress, chunk => {
    buffered += chunk.byteLength
    if (buffered > MAX_IN_MEMORY_BYTES) throw new TransferUnavailable('Too large to hold in memory')
    chunks.push(chunk)
  })
  if (savedBytes + buffered > MAX_SAVED_BYTES) throw new TransferUnavailable('Download memory limit reached')
  const type = response.headers.get('content-type') || 'application/octet-stream'
  signal.throwIfAborted()
  saveBlob(new Blob(chunks as BlobPart[], { type }), savedName)
}

function saveBlob(blob: Blob, filename: string) {
  const href = URL.createObjectURL(blob)
  savedBytes += blob.size
  const release = () => {
    URL.revokeObjectURL(href)
    savedBytes -= blob.size
  }
  const link = document.createElement('a')
  link.href = href
  link.download = filename
  document.body.appendChild(link)
  try {
    link.click()
    // Keep the URL valid while the browser starts saving the download.
    setTimeout(release, 15_000)
  } catch (error) {
    release()
    throw error
  } finally {
    link.remove()
  }
}

type DownloadFileHandle = {
  getFile: () => Promise<File>
  isSameEntry: (other: DownloadFileHandle) => Promise<boolean>
  createWritable: () => Promise<{ write: (data: Uint8Array) => Promise<void>; close: () => Promise<void>; abort: () => Promise<void> }>
}

type DirectoryHandle = {
  getFileHandle: (name: string, options: { create: boolean }) => Promise<DownloadFileHandle>
  removeEntry: (name: string) => Promise<void>
}

/** Chromium can stream large files straight to a folder the user picks. */
export function canStreamToDisk(): boolean {
  return typeof window !== 'undefined' && typeof (window as unknown as { showDirectoryPicker?: unknown }).showDirectoryPicker === 'function'
}

/** Must run inside the click handler (user activation). */
export async function pickDownloadFolder(): Promise<DirectoryHandle | 'cancelled' | null> {
  try {
    return await (window as unknown as { showDirectoryPicker: (options: object) => Promise<DirectoryHandle> })
      .showDirectoryPicker({ mode: 'readwrite', startIn: 'downloads' })
  } catch (error) {
    return error instanceof DOMException && error.name === 'AbortError' ? 'cancelled' : null
  }
}

async function newFolderFile(folder: DirectoryHandle, filename: string, signal: AbortSignal) {
  const dot = filename.lastIndexOf('.')
  const stem = dot > 0 ? filename.slice(0, dot) : filename
  const extension = dot > 0 ? filename.slice(dot) : ''
  for (let suffix = 0; suffix < 1000; suffix++) {
    signal.throwIfAborted()
    const name = suffix ? `${stem} (${suffix})${extension}` : filename
    try {
      await folder.getFileHandle(name, { create: false })
    } catch (error) {
      if (error instanceof DOMException && error.name === 'TypeMismatchError') continue
      if (!(error instanceof DOMException) || error.name !== 'NotFoundError') throw error
      signal.throwIfAborted()
      return { name, handle: await folder.getFileHandle(name, { create: true }) }
    }
  }
  throw new Error('No available filename')
}

async function removeEmptyDownload(folder: DirectoryHandle, created: Awaited<ReturnType<typeof newFolderFile>>) {
  try {
    const current = await folder.getFileHandle(created.name, { create: false })
    if (await created.handle.isSameEntry(current) && (await current.getFile()).size === 0) {
      await folder.removeEntry(created.name)
    }
  } catch {
    // Cleanup is best effort if folder permission was revoked or the file moved.
  }
}

export async function downloadToFolder(
  folder: DirectoryHandle,
  url: string,
  filename: string,
  signal: AbortSignal,
  onProgress: (progress: TransferProgress, chunkBytes: number) => void,
): Promise<void> {
  const response = await openTransfer(url, signal)
  let created: Awaited<ReturnType<typeof newFolderFile>> | undefined
  let writable
  try {
    created = await newFolderFile(folder, filename, signal)
    signal.throwIfAborted()
    writable = await created.handle.createWritable()
  } catch (error) {
    void response.body?.cancel().catch(() => {})
    if (created) await removeEmptyDownload(folder, created)
    if (signal.aborted) throw error
    throw new TransferUnavailable('Unable to open the destination file')
  }
  try {
    await pump(response, signal, onProgress, chunk => writable.write(chunk))
    signal.throwIfAborted()
    await writable.close()
  } catch (error) {
    await writable.abort().catch(() => {})
    await removeEmptyDownload(folder, created)
    throw error
  }
}

/** "4 min" / "45 s" style remaining time, rounded so it does not flicker. */
export function formatRemaining(seconds: number | null | undefined, language: string): string | null {
  if (seconds == null || !Number.isFinite(seconds) || seconds <= 0) return null
  if (seconds < 60) {
    const rounded = Math.max(5, Math.ceil(seconds / 5) * 5)
    return new Intl.NumberFormat(language, { style: 'unit', unit: 'second', unitDisplay: 'short' }).format(rounded)
  }
  const minutes = Math.ceil(seconds / 60)
  if (minutes < 60) return new Intl.NumberFormat(language, { style: 'unit', unit: 'minute', unitDisplay: 'short' }).format(minutes)
  const hours = Math.floor(minutes / 60)
  const rest = minutes % 60
  const h = new Intl.NumberFormat(language, { style: 'unit', unit: 'hour', unitDisplay: 'narrow' }).format(hours)
  return rest ? `${h} ${new Intl.NumberFormat(language, { style: 'unit', unit: 'minute', unitDisplay: 'narrow' }).format(rest)}` : h
}
