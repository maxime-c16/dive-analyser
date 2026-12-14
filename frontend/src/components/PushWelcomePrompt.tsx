import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Bell } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { getPushConfig } from '../services/notificationsApi'
import { enablePushDevice, getExistingPushSubscription, pushSupported } from '../services/pushSubscription'
import { useModalOverlay } from '../utils/overlays'

export default function PushWelcomePrompt({ accountId }: { accountId: number }) {
  const { t } = useTranslation()
  const storageKey = `dive-analyser:push-welcome:v1:${accountId}`
  const dialogRef = useRef<HTMLElement>(null)
  const [publicKey, setPublicKey] = useState('')
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    if (!pushSupported() || Notification.permission !== 'default') return
    let active = true
    void (async () => {
      try {
        if (localStorage.getItem(storageKey)) return
        const { publicKey } = await getPushConfig()
        if (!active || !publicKey) return
        const existing = await getExistingPushSubscription()
        if (active && !existing && Notification.permission === 'default' && !localStorage.getItem(storageKey)) {
          setPublicKey(publicKey)
        }
      } catch {
        // The prompt is optional when storage or push configuration is unavailable.
      }
    })()
    return () => { active = false }
  }, [storageKey])

  const dismiss = () => {
    try { localStorage.setItem(storageKey, '1') } catch { /* Close even if persistence fails. */ }
    setPublicKey('')
  }

  useModalOverlay(dialogRef, {
    enabled: !!publicKey,
    onClose: () => { if (!busy) dismiss() },
  })

  const enable = async () => {
    if (busy) return
    setBusy(true)
    setFailed(false)
    try {
      await enablePushDevice(publicKey)
      dismiss()
    } catch (error) {
      if (error instanceof Error && error.message === 'permission-denied') dismiss()
      else setFailed(true)
    } finally {
      setBusy(false)
    }
  }

  if (!publicKey) return null

  return createPortal(
    <div className="fixed inset-0 z-50 grid place-items-center overflow-y-auto bg-black/60 p-4">
      <section
        ref={dialogRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-labelledby="push-welcome-title"
        aria-describedby="push-welcome-description"
        aria-busy={busy}
        className="w-full max-w-sm rounded-xl border border-app bg-app-panel p-5 text-app-text shadow-2xl outline-none sm:p-6"
      >
        <Bell className="mb-3 h-6 w-6 text-app-accent" aria-hidden="true" />
        <h2 id="push-welcome-title" className="text-lg font-semibold">{t('account.pushWelcomeTitle')}</h2>
        <p id="push-welcome-description" className="mt-2 text-sm leading-6 text-app-muted">
          {t('account.pushWelcomeDesc')}
        </p>
        {failed && <p role="alert" className="mt-3 text-sm text-red-400">{t('account.pushError')}</p>}
        <div className="mt-5 flex flex-wrap justify-end gap-2">
          <button type="button" disabled={busy} onClick={dismiss} className="touch-target rounded-md px-3 text-sm font-medium disabled:opacity-60">
            {t('account.pushWelcomeLater')}
          </button>
          <button type="button" disabled={busy} onClick={() => void enable()} className="touch-target rounded-md border border-app-accent bg-app-accent/10 px-3 text-sm font-semibold text-app-accent disabled:opacity-60">
            {t(busy ? 'account.pushWorking' : 'account.pushWelcomeEnable')}
          </button>
        </div>
      </section>
    </div>,
    document.body,
  )
}
