import { useEffect, useState, type ReactNode } from 'react'
import { Check, Copy, Download } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { useAuth } from '../../contexts/AuthContext'
import PhotosSaveButton from './PhotosSaveButton'
import {
  canShareFiles,
  createShortcutLink,
  deleteShortcutLink,
  getAutosave,
  setAutosave,
  type AutosaveState,
} from '../../services/photosAutosave'

/** Signed Shortcut served by the app; it asks for the personal link on install. */
export const SHORTCUT_FILE = '/shortcuts/Dive%20Analyser%20Photos.shortcut'

type ToggleProps = { checked: boolean; onChange: () => void; label: string; disabled?: boolean }

const button = 'inline-flex min-h-11 items-center justify-center gap-2 px-4 text-sm disabled:opacity-60'
const quiet = 'inline-flex min-h-11 items-center justify-center rounded-lg px-3 text-sm font-medium text-app-muted hover:text-app-text disabled:opacity-60'

function Step({ number, children }: { number: number; children: ReactNode }) {
  return (
    <li className="flex gap-3">
      <span className="grid h-7 w-7 shrink-0 place-items-center rounded-full bg-app-accent-soft text-xs font-semibold text-app-accent" aria-hidden>
        {number}
      </span>
      <div className="min-w-0 flex-1 pt-0.5">{children}</div>
    </li>
  )
}

export default function PhotosAutosaveSettings({ Toggle }: { Toggle: React.ComponentType<ToggleProps> }) {
  const { t, i18n } = useTranslation()
  const account = useAuth().user?.user_id
  const [state, setState] = useState<AutosaveState | null>(null)
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  // Shown once: the server only keeps a hash of the link.
  const [link, setLink] = useState('')
  const [copied, setCopied] = useState(false)

  useEffect(() => {
    let live = true
    getAutosave(account).then(next => { if (live) setState(next) }).catch(() => { if (live) setFailed(true) })
    return () => { live = false }
  }, [account])

  const run = async (action: () => Promise<AutosaveState & { url?: string }>) => {
    setBusy(true)
    setFailed(false)
    try {
      const next = await action()
      setState(next)
      if (next.url) { setLink(next.url); setCopied(false) }
      if (!next.shortcut.linked) setLink('')
    } catch {
      setFailed(true)
    } finally {
      setBusy(false)
    }
  }

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(link)
      setCopied(true)
    } catch {
      setCopied(false)
    }
  }

  const card = 'rounded-2xl border border-app bg-app-panel p-5 sm:p-6'
  if (!state || !state.available) {
    return (
      <section aria-label={t('photosAutosave.title')} className={card}>
        <h2 className="text-base font-semibold text-app-text">{t('photosAutosave.title')}</h2>
        <p role={failed ? 'alert' : 'status'} className="mt-2 text-sm text-app-muted">{t(failed || state ? 'photosAutosave.loadError' : 'common.loading')}</p>
      </section>
    )
  }
  const lastUsed = state.shortcut.last_used_at
    ? new Date(state.shortcut.last_used_at).toLocaleString(i18n.language, { dateStyle: 'medium', timeStyle: 'short' })
    : null
  return (
    <section aria-label={t('photosAutosave.title')} className={card}>
      <h2 className="text-base font-semibold text-app-text">{t('photosAutosave.title')}</h2>
      <p className="mt-1 text-sm text-app-muted">{t('photosAutosave.intro')}</p>

      <div className="mt-4 divide-y divide-[var(--app-border)] border-t border-app">
        <div className="flex items-center justify-between gap-4 py-3">
          <div className="min-w-0">
            <div className="text-sm font-medium text-app-text">{t('photosAutosave.toggle')}</div>
            <div className="text-xs text-app-muted">{t('photosAutosave.toggleDesc')}</div>
          </div>
          <Toggle checked={state.enabled} disabled={busy} label={t('photosAutosave.toggle')}
            onChange={() => void run(() => setAutosave(!state.enabled))} />
        </div>

        {state.enabled && (
          <div className="py-3">
            <p className="text-sm text-app-text">{t('photosAutosave.pending', { count: state.pending })}</p>
            {state.pending > 0 && (canShareFiles()
              ? <PhotosSaveButton className="mt-3" state={state} onState={setState} />
              : <p className="mt-1 text-xs text-app-muted">{t('photosAutosave.phoneOnly')}</p>)}
          </div>
        )}
      </div>
      {failed && <p role="alert" className="mt-2 text-sm text-red-400">{t('photosAutosave.saveError')}</p>}

      {state.enabled && (
        <section aria-labelledby="photos-shortcut-heading" className="mt-2 border-t border-app pt-5">
          <h3 id="photos-shortcut-heading" className="text-sm font-semibold text-app-text">{t('photosAutosave.shortcutTitle')}</h3>
          <p className="mt-1 text-sm text-app-muted">{t('photosAutosave.shortcutIntro')}</p>
          <ol className="mt-4 space-y-5">
            <Step number={1}>
              <p className="text-sm leading-6 text-app-text">{t('photosAutosave.stepLink')}</p>
              {link && (
                <div className="mt-2 flex gap-2">
                  <input readOnly value={link} aria-label={t('photosAutosave.linkLabel')} onFocus={event => event.currentTarget.select()}
                    className="app-input min-h-11 min-w-0 flex-1 py-0 text-xs" />
                  <button type="button" onClick={() => void copy()} className={`app-btn-secondary ${button} shrink-0`}>
                    {copied ? <Check className="h-4 w-4" aria-hidden /> : <Copy className="h-4 w-4" aria-hidden />}
                    {t(copied ? 'photosAutosave.copied' : 'photosAutosave.copy')}
                  </button>
                </div>
              )}
              {!link && state.shortcut.linked && (
                <p className="mt-1 text-xs text-app-muted">
                  {lastUsed ? t('photosAutosave.linkUsed', { date: lastUsed }) : t('photosAutosave.linkUnused')}
                </p>
              )}
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <button type="button" disabled={busy}
                  onClick={() => { if (!state.shortcut.linked || window.confirm(t('photosAutosave.replaceConfirm'))) void run(createShortcutLink) }}
                  className={`${state.shortcut.linked ? 'app-btn-secondary' : 'app-btn-primary'} ${button}`}>
                  {t(state.shortcut.linked ? 'photosAutosave.newLink' : 'photosAutosave.createLink')}
                </button>
                {state.shortcut.linked && (
                  <button type="button" disabled={busy} onClick={() => { if (window.confirm(t('photosAutosave.deleteConfirm'))) void run(deleteShortcutLink) }} className={quiet}>
                    {t('photosAutosave.deleteLink')}
                  </button>
                )}
              </div>
            </Step>
            <Step number={2}>
              <p className="text-sm leading-6 text-app-text">{t('photosAutosave.stepInstall')}</p>
              <a href={SHORTCUT_FILE} download target="_blank" rel="noopener" className={`app-btn-secondary ${button} mt-2`}>
                <Download className="h-4 w-4" aria-hidden />
                {t('photosAutosave.install')}
              </a>
            </Step>
            <Step number={3}>
              <p className="text-sm leading-6 text-app-text">{t('photosAutosave.stepAutomation')}</p>
            </Step>
          </ol>
          <p className="mt-5 text-xs text-app-muted">{t('photosAutosave.linkPrivate')}</p>
        </section>
      )}
    </section>
  )
}
