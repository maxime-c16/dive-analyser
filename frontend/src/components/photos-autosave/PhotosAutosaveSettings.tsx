import { useEffect, useState } from 'react'
import { Check, Copy, Download } from 'lucide-react'
import { useTranslation } from 'react-i18next'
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

export default function PhotosAutosaveSettings({ Toggle }: { Toggle: React.ComponentType<ToggleProps> }) {
  const { t, i18n } = useTranslation()
  const [state, setState] = useState<AutosaveState | null>(null)
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  // Shown once: the server only keeps a hash of the link.
  const [link, setLink] = useState('')
  const [copied, setCopied] = useState(false)

  useEffect(() => {
    let live = true
    getAutosave().then(next => { if (live) setState(next) }).catch(() => { if (live) setFailed(true) })
    return () => { live = false }
  }, [])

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

  if (!state) {
    return (
      <section aria-label={t('photosAutosave.title')} className="rounded-2xl border border-app bg-app-panel p-5 sm:p-6">
        <h2 className="text-base font-semibold text-app-text">{t('photosAutosave.title')}</h2>
        <p role={failed ? 'alert' : 'status'} className="mt-2 text-sm text-app-muted">{t(failed ? 'photosAutosave.loadError' : 'common.loading')}</p>
      </section>
    )
  }
  if (!state.available) return null

  const lastUsed = state.shortcut.last_used_at
    ? new Date(state.shortcut.last_used_at).toLocaleString(i18n.language, { dateStyle: 'medium', timeStyle: 'short' })
    : null
  return (
    <section aria-label={t('photosAutosave.title')} className="rounded-2xl border border-app bg-app-panel p-5 sm:p-6">
      <h2 className="text-base font-semibold text-app-text">{t('photosAutosave.title')}</h2>
      <p className="mt-1 text-sm text-app-muted">{t('photosAutosave.intro')}</p>
      <div className="mt-3 flex items-center justify-between gap-4 border-t border-app py-3">
        <div>
          <div className="text-sm font-medium text-app-text">{t('photosAutosave.toggle')}</div>
          <div className="text-xs text-app-muted">{t('photosAutosave.toggleDesc')}</div>
        </div>
        <Toggle checked={state.enabled} disabled={busy} label={t('photosAutosave.toggle')}
          onChange={() => void run(() => setAutosave(!state.enabled))} />
      </div>
      {failed && <p role="alert" className="text-sm text-red-400">{t('photosAutosave.saveError')}</p>}

      {state.enabled && (
        <>
          <div className="border-t border-app py-3">
            <p className="text-sm text-app-text">{t('photosAutosave.pending', { count: state.pending })}</p>
            {state.pending > 0 && (canShareFiles()
              ? <PhotosSaveButton className="mt-2" state={state} onState={setState} />
              : <p className="mt-1 text-xs text-app-muted">{t('photosAutosave.phoneOnly')}</p>)}
          </div>

          <section aria-labelledby="photos-shortcut-heading" className="border-t border-app pt-4">
            <h3 id="photos-shortcut-heading" className="text-sm font-semibold text-app-text">{t('photosAutosave.shortcutTitle')}</h3>
            <p className="mt-1 text-xs text-app-muted">{t('photosAutosave.shortcutIntro')}</p>
            <ol className="mt-3 list-decimal space-y-3 pl-5 text-sm text-app-text">
              <li>
                {t('photosAutosave.stepLink')}
                {link ? (
                  <div className="mt-2 flex flex-wrap items-center gap-2">
                    <input readOnly value={link} aria-label={t('photosAutosave.linkLabel')} onFocus={event => event.currentTarget.select()}
                      className="app-input min-w-0 flex-1 text-xs" />
                    <button type="button" onClick={() => void copy()}
                      className="touch-target inline-flex items-center gap-2 rounded-md border border-app px-3 text-sm font-medium">
                      {copied ? <Check className="h-4 w-4" aria-hidden /> : <Copy className="h-4 w-4" aria-hidden />}
                      {t(copied ? 'photosAutosave.copied' : 'photosAutosave.copy')}
                    </button>
                  </div>
                ) : state.shortcut.linked ? (
                  <p className="mt-1 text-xs text-app-muted">
                    {lastUsed ? t('photosAutosave.linkUsed', { date: lastUsed }) : t('photosAutosave.linkUnused')}
                  </p>
                ) : null}
                <div className="mt-2 flex flex-wrap gap-2">
                  <button type="button" disabled={busy}
                    onClick={() => { if (!state.shortcut.linked || window.confirm(t('photosAutosave.replaceConfirm'))) void run(createShortcutLink) }}
                    className="touch-target rounded-md border border-app-accent bg-app-accent/10 px-3 text-sm font-semibold text-app-accent disabled:opacity-60">
                    {t(state.shortcut.linked ? 'photosAutosave.newLink' : 'photosAutosave.createLink')}
                  </button>
                  {state.shortcut.linked && (
                    <button type="button" disabled={busy} onClick={() => void run(deleteShortcutLink)}
                      className="touch-target rounded-md px-3 text-sm font-medium text-app-muted hover:text-app-text disabled:opacity-60">
                      {t('photosAutosave.deleteLink')}
                    </button>
                  )}
                </div>
              </li>
              <li>
                {t('photosAutosave.stepInstall')}
                <div className="mt-2">
                  <a href={SHORTCUT_FILE} download target="_blank" rel="noopener"
                    className="touch-target inline-flex items-center gap-2 rounded-md border border-app px-3 text-sm font-medium">
                    <Download className="h-4 w-4" aria-hidden />
                    {t('photosAutosave.install')}
                  </a>
                </div>
              </li>
              <li>{t('photosAutosave.stepAutomation')}</li>
            </ol>
            <p className="mt-3 text-xs text-app-muted">{t('photosAutosave.linkPrivate')}</p>
          </section>
        </>
      )}
    </section>
  )
}
