/**
 * "Add to home screen" support for the onboarding journey.
 *
 * Chrome/Edge fire `beforeinstallprompt` once, early, and only to listeners
 * that already exist: main.tsx calls captureInstallPrompt() before React
 * mounts so a lazily loaded page can still offer the native dialog.
 */
type InstallPromptEvent = Event & {
  prompt: () => Promise<void>
  userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }>
}

export type InstallRoute =
  | 'installed'
  | 'prompt'
  | 'iosSafari'
  | 'iosOtherBrowser'
  | 'inAppBrowser'
  | 'androidManual'
  | 'desktop'

let deferred: InstallPromptEvent | null = null
let installedNow = false
const listeners = new Set<() => void>()
const notify = () => listeners.forEach(listener => listener())

export function captureInstallPrompt() {
  if (typeof window === 'undefined') return
  window.addEventListener('beforeinstallprompt', event => {
    event.preventDefault()
    deferred = event as InstallPromptEvent
    notify()
  })
  window.addEventListener('appinstalled', () => {
    deferred = null
    installedNow = true
    notify()
  })
}

export function onInstallChange(listener: () => void) {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

export function isStandalone(): boolean {
  if (typeof window === 'undefined') return false
  const nav = window.navigator as Navigator & { standalone?: boolean }
  return nav.standalone === true || window.matchMedia?.('(display-mode: standalone)').matches === true
}

const IN_APP = /FBAN|FBAV|FB_IAB|FBIOS|Instagram|Messenger|WhatsApp|Snapchat|TikTok|musical_ly|LinkedInApp|Line\//i

/** iPhone/iPad (iPadOS reports as a Mac with touch): downloads there open Safari's download page. */
export function isAppleTouchDevice(ua = typeof navigator === 'undefined' ? '' : navigator.userAgent,
  touchPoints = typeof navigator === 'undefined' ? 0 : navigator.maxTouchPoints || 0): boolean {
  return /iPhone|iPad|iPod/i.test(ua) || (/Macintosh/i.test(ua) && touchPoints > 1)
}

export function installRoute(ua = typeof navigator === 'undefined' ? '' : navigator.userAgent,
  touchPoints = typeof navigator === 'undefined' ? 0 : navigator.maxTouchPoints || 0): InstallRoute {
  if (installedNow || isStandalone()) return 'installed'
  if (IN_APP.test(ua)) return 'inAppBrowser'
  const ios = isAppleTouchDevice(ua, touchPoints)
  if (ios) return /CriOS|FxiOS|EdgiOS|OPiOS|GSA\//i.test(ua) ? 'iosOtherBrowser' : 'iosSafari'
  if (deferred) return 'prompt'
  return /Android/i.test(ua) ? 'androidManual' : 'desktop'
}

/** Shows the browser's own install dialog; true when the member accepted. */
export async function promptInstall(): Promise<boolean> {
  const event = deferred
  if (!event) return false
  deferred = null
  try {
    await event.prompt()
    const { outcome } = await event.userChoice
    if (outcome === 'accepted') installedNow = true
    return outcome === 'accepted'
  } catch {
    return false
  } finally {
    notify()
  }
}
