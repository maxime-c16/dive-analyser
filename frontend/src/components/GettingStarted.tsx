import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { Bell, Camera, Check, ChevronDown, Smartphone, Sparkles, X } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { useAuth, type AuthUser } from '../contexts/AuthContext'
import { getPushConfig } from '../services/notificationsApi'
import { enablePushDevice, getExistingPushSubscription, pushSupported } from '../services/pushSubscription'
import { installRoute, onInstallChange, promptInstall, type InstallRoute } from '../services/installApp'
import { uploadAvatar } from '../services/communityApi'

/** Members see the journey until they finish it or hide it; ?onboarding=1 reopens it. */
export const journeyKey = (accountId: number, part: 'hidden' | 'watched') =>
  `dive-analyser:onboarding:v1:${accountId}:${part}`

function readFlag(key: string) {
  try { return localStorage.getItem(key) === '1' } catch { return false }
}
function writeFlag(key: string, value: boolean) {
  try { if (value) localStorage.setItem(key, '1'); else localStorage.removeItem(key) } catch { /* Session-only. */ }
}

/** The journey replaces the standalone push prompt for members who still have it open. */
export function journeyOpen(user: Pick<AuthUser, 'user_id' | 'is_admin'> | null): boolean {
  return !!user && !user.is_admin && !readFlag(journeyKey(user.user_id, 'hidden'))
}

type PushState = 'checking' | 'ready' | 'busy' | 'done' | 'denied' | 'needsInstall' | 'unsupported' | 'failed'

function usePushStep(route: InstallRoute): [PushState, () => void] {
  const [state, setState] = useState<PushState>('checking')
  const key = useRef('')
  useEffect(() => {
    let live = true
    void (async () => {
      // iPhone push only exists in the home-screen app, whatever the tab exposes.
      if (route === 'iosSafari' || route === 'iosOtherBrowser' || route === 'inAppBrowser') { setState('needsInstall'); return }
      if (!pushSupported()) { setState('unsupported'); return }
      if (Notification.permission === 'denied') { setState('denied'); return }
      const existing = Notification.permission === 'granted' ? await getExistingPushSubscription() : null
      if (!live) return
      if (existing) { setState('done'); return }
      try {
        const { publicKey } = await getPushConfig()
        if (!live) return
        key.current = publicKey
        setState(publicKey ? 'ready' : 'unsupported')
      } catch { if (live) setState('unsupported') }
    })()
    return () => { live = false }
  }, [route])
  const enable = () => {
    if (state !== 'ready' && state !== 'failed') return
    setState('busy')
    // No await before this call: iOS only grants the prompt inside the tap.
    enablePushDevice(key.current).then(() => setState('done'), (error: unknown) => {
      setState(error instanceof Error && error.message === 'permission-denied' ? 'denied' : 'failed')
    })
  }
  return [state, enable]
}

/** Phone photos are often over the 2 MB avatar limit: re-encode to a small JPEG. */
async function shrinkPhoto(file: File): Promise<File> {
  try {
    const bitmap = await createImageBitmap(file)
    const scale = Math.min(1, 640 / Math.max(bitmap.width, bitmap.height))
    const canvas = document.createElement('canvas')
    canvas.width = Math.round(bitmap.width * scale)
    canvas.height = Math.round(bitmap.height * scale)
    canvas.getContext('2d')?.drawImage(bitmap, 0, 0, canvas.width, canvas.height)
    bitmap.close?.()
    const blob = await new Promise<Blob | null>(resolve => canvas.toBlob(resolve, 'image/jpeg', 0.85))
    return blob ? new File([blob], 'avatar.jpg', { type: 'image/jpeg' }) : file
  } catch {
    return file
  }
}

type Fold = { open: boolean; onToggle: () => void }

/** One row of the journey: only the open step shows its explanation and action. */
function Step({ done, icon, title, open, onToggle, children }: Fold & { done: boolean; icon: ReactNode; title: string; children?: ReactNode }) {
  return (
    <li className={`rounded-lg border ${open ? 'border-app-strong' : 'border-app'}`}>
      <button type="button" aria-expanded={open} onClick={onToggle} className="flex min-h-12 w-full items-center gap-3 px-3 py-2 text-left">
        <span
          className={`grid h-8 w-8 shrink-0 place-items-center rounded-full ${done ? 'bg-app-accent text-app-accent-ink' : 'bg-[var(--app-hover)] text-app-accent'}`}
          aria-hidden
        >
          {done ? <Check className="h-4 w-4" /> : icon}
        </span>
        <span className={`min-w-0 flex-1 text-sm font-medium leading-6 ${done ? 'text-app-muted line-through decoration-app-muted/50' : 'text-app-text'}`}>{title}</span>
        <ChevronDown className={`h-4 w-4 shrink-0 text-app-muted transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden />
      </button>
      {open && <div className="px-3 pb-3 pl-14">{children}</div>}
    </li>
  )
}

const actionClass = 'mt-2 inline-flex min-h-11 items-center gap-2 rounded-lg bg-app-accent px-4 text-sm font-semibold text-app-accent-ink hover:opacity-90 disabled:opacity-60 sm:min-h-9'
const noteClass = 'text-sm leading-6 text-app-muted'

function InstallStep({ route, onInstalled, ...fold }: Fold & { route: InstallRoute; onInstalled: () => void }) {
  const { t } = useTranslation()
  const done = route === 'installed'
  const lines = route === 'iosSafari' || route === 'iosOtherBrowser' || route === 'inAppBrowser' || route === 'androidManual'
    ? (['step1', 'step2', 'step3'] as const).map(step => t(`onboarding.install.${route}.${step}`))
    : []
  return (
    <Step {...fold} done={done} icon={<Smartphone className="h-4 w-4" />} title={t('onboarding.install.title')}>
      {done ? <p className={noteClass}>{t('onboarding.install.done')}</p> : <>
        <p className={noteClass}>{t('onboarding.install.description')}</p>
        {route === 'prompt' && (
          <button type="button" className={actionClass} onClick={() => { void promptInstall().then(ok => { if (ok) onInstalled() }) }}>
            {t('onboarding.install.installPrompt')}
          </button>
        )}
        {lines.length > 0 && <>
          <ol className="mt-2 list-decimal space-y-1.5 pl-5 text-sm leading-6 text-app-text">
            {lines.map(line => <li key={line}>{line}</li>)}
          </ol>
          {route !== 'inAppBrowser' && <p className={`${noteClass} mt-2`}>{t('onboarding.install.afterInstall')}</p>}
        </>}
      </>}
    </Step>
  )
}

export default function GettingStarted() {
  const { user, refresh } = useAuth()
  const { t } = useTranslation()
  const [params, setParams] = useSearchParams()
  const forced = params.get('onboarding') === '1'
  const [hidden, setHidden] = useState(() => !user || readFlag(journeyKey(user.user_id, 'hidden')))
  const [watched, setWatched] = useState(() => !!user && readFlag(journeyKey(user.user_id, 'watched')))
  const [route, setRoute] = useState<InstallRoute>(() => installRoute())
  const [push, enablePush] = usePushStep(route)
  const [photoState, setPhotoState] = useState<'idle' | 'busy' | 'error'>('idle')
  // undefined = follow the first unfinished step; null = everything folded.
  const [chosen, setChosen] = useState<string | null | undefined>(undefined)
  useEffect(() => onInstallChange(() => setRoute(installRoute())), [])
  useEffect(() => {
    if (forced && user) { writeFlag(journeyKey(user.user_id, 'hidden'), false); setHidden(false) }
  }, [forced, user])

  if (!user || (user.is_admin && !forced) || (hidden && !forced)) return null

  const hide = () => {
    writeFlag(journeyKey(user.user_id, 'hidden'), true)
    setHidden(true)
    if (forced) { const next = new URLSearchParams(params); next.delete('onboarding'); setParams(next, { replace: true }) }
  }
  const showInstall = route !== 'desktop'
  const status = [
    ...(showInstall ? [['install', route === 'installed'] as const] : []),
    ['notifications', push === 'done'] as const,
    ['photo', !!user.avatar_url] as const,
    ['watch', watched] as const,
  ]
  const doneCount = status.filter(([, done]) => done).length
  const complete = doneCount === status.length
  const current = status.find(([, done]) => !done)?.[0] ?? null
  const shown = chosen === undefined ? current : chosen
  const fold = (key: string): Fold => ({ open: shown === key, onToggle: () => setChosen(shown === key ? null : key) })

  const onPhoto = async (file: File | undefined) => {
    if (!file) return
    setPhotoState('busy')
    try {
      await uploadAvatar(await shrinkPhoto(file))
      await refresh()
      setPhotoState('idle')
    } catch {
      setPhotoState('error')
    }
  }

  return (
    <section aria-labelledby="getting-started-title" className="mt-3 rounded-xl border border-app bg-app-panel p-4 sm:p-5">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 id="getting-started-title" className="text-base font-semibold text-app-text">{t('onboarding.title')}</h2>
          <p className="mt-0.5 text-sm text-app-muted">
            {complete ? t('onboarding.allDone') : t('onboarding.subtitle')}
          </p>
        </div>
        <button
          type="button"
          onClick={hide}
          aria-label={t('onboarding.dismiss')}
          className="touch-target -mr-2 -mt-2 inline-flex shrink-0 items-center justify-center rounded-lg text-app-muted hover:text-app-text"
        >
          <X className="h-4 w-4" aria-hidden />
        </button>
      </div>
      <div className="mt-3 flex items-center gap-3">
        <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-[var(--app-hover)]" aria-hidden>
          <div className="h-full rounded-full bg-app-accent transition-all" style={{ width: `${(doneCount / status.length) * 100}%` }} />
        </div>
        <span className="shrink-0 text-xs tabular-nums text-app-muted">
          {t('onboarding.progress', { done: doneCount, total: status.length })}
        </span>
      </div>
      <ol className="mt-3 grid gap-2">
        {showInstall && <InstallStep {...fold('install')} route={route} onInstalled={() => setRoute(installRoute())} />}
        <Step {...fold('notifications')} done={push === 'done'} icon={<Bell className="h-4 w-4" />} title={t('onboarding.notifications.title')}>
          {push === 'done' && <p className={noteClass}>{t('onboarding.notifications.done')}</p>}
          {(push === 'ready' || push === 'busy' || push === 'failed') && <>
            <p className={noteClass}>{t('onboarding.notifications.description')}</p>
            <button type="button" className={actionClass} disabled={push === 'busy'} onClick={enablePush}>
              {t(push === 'busy' ? 'onboarding.notifications.busy' : 'onboarding.notifications.action')}
            </button>
            {push === 'failed' && <p role="alert" className="mt-1 text-sm text-red-400">{t('onboarding.notifications.error')}</p>}
          </>}
          {(push === 'needsInstall' || push === 'denied' || push === 'unsupported') && (
            <p className={noteClass}>{t(`onboarding.notifications.${push}`)}</p>
          )}
        </Step>
        <Step {...fold('photo')} done={!!user.avatar_url} icon={<Camera className="h-4 w-4" />} title={t('onboarding.photo.title')}>
          {user.avatar_url ? <p className={noteClass}>{t('onboarding.photo.done')}</p> : <>
            <p className={noteClass}>{t('onboarding.photo.description')}</p>
            <label className={`${actionClass} cursor-pointer ${photoState === 'busy' ? 'pointer-events-none opacity-60' : ''}`}>
              {t(photoState === 'busy' ? 'onboarding.photo.busy' : 'onboarding.photo.action')}
              <input
                type="file"
                accept="image/*"
                className="sr-only"
                disabled={photoState === 'busy'}
                onChange={event => { const file = event.target.files?.[0]; event.target.value = ''; void onPhoto(file) }}
              />
            </label>
            {photoState === 'error' && <p role="alert" className="mt-1 text-sm text-red-400">{t('onboarding.photo.error')}</p>}
          </>}
        </Step>
        <Step {...fold('watch')} done={watched} icon={<Sparkles className="h-4 w-4" />} title={t('onboarding.watch.title')}>
          {watched ? <p className={noteClass}>{t('onboarding.watch.done')}</p> : <>
            <p className={noteClass}>{t('onboarding.watch.description')}</p>
            <Link
              to="/dives/for-you"
              className={actionClass}
              onClick={() => { writeFlag(journeyKey(user.user_id, 'watched'), true); setWatched(true) }}
            >
              {t('onboarding.watch.action')}
            </Link>
          </>}
        </Step>
      </ol>
      {complete && (
        <button type="button" onClick={hide} className="mt-3 inline-flex min-h-11 items-center text-sm font-medium text-app-accent hover:underline sm:min-h-9">
          {t('onboarding.dismiss')}
        </button>
      )}
    </section>
  )
}
