import React, { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { getFeedPreferences, resetFeedHistory, setFeedPreferences } from '../../services/reelsFeedApi'

type Props = {
  /** Account's shared switch (see Account). */
  Toggle: React.ComponentType<{ checked: boolean; onChange: () => void; label: string; disabled?: boolean }>
}

/** Account → For You: keep my dives out of recommendations, and forget what the feed learned. */
export default function ForYouSettings({ Toggle }: Props) {
  const { t } = useTranslation()
  const [recommendMine, setRecommendMine] = useState(true)
  const [loaded, setLoaded] = useState(false)
  const [saving, setSaving] = useState(false)
  const [resetting, setResetting] = useState(false)
  const [message, setMessage] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null)

  useEffect(() => {
    let live = true
    getFeedPreferences()
      .then((prefs) => {
        if (!live) return
        setRecommendMine(prefs.recommend_my_dives)
        setLoaded(true)
      })
      .catch(() => {
        if (live) setMessage({ kind: 'error', text: t('forYou.settings.loadError') })
      })
    return () => {
      live = false
    }
  }, [t])

  const toggle = async () => {
    const next = !recommendMine
    setSaving(true)
    setMessage(null)
    setRecommendMine(next)
    try {
      setRecommendMine((await setFeedPreferences({ recommend_my_dives: next })).recommend_my_dives)
    } catch {
      setRecommendMine(!next)
      setMessage({ kind: 'error', text: t('forYou.settings.saveError') })
    } finally {
      setSaving(false)
    }
  }

  const reset = async () => {
    if (!window.confirm(t('forYou.settings.resetConfirm'))) return
    setResetting(true)
    setMessage(null)
    try {
      await resetFeedHistory()
      setMessage({ kind: 'ok', text: t('forYou.settings.resetDone') })
    } catch {
      setMessage({ kind: 'error', text: t('forYou.settings.saveError') })
    } finally {
      setResetting(false)
    }
  }

  return (
    <section aria-labelledby="for-you-settings" className="rounded-2xl border border-app bg-app-panel p-5 sm:p-6">
      <h2 id="for-you-settings" className="text-base font-semibold text-app-text">{t('forYou.title')}</h2>
      <p className="mt-1 text-sm text-app-muted">{t('forYou.settings.intro')}</p>
      <div className="mt-3 divide-y divide-[var(--app-border)]">
        <div className="flex items-center justify-between gap-4 py-3">
          <div>
            <div className="text-sm font-medium text-app-text">{t('forYou.settings.recommendMine')}</div>
            <div className="text-xs text-app-muted">{t('forYou.settings.recommendMineDesc')}</div>
          </div>
          <Toggle
            checked={recommendMine}
            onChange={() => void toggle()}
            label={t('forYou.settings.recommendMine')}
            disabled={!loaded || saving}
          />
        </div>
        <div className="flex flex-wrap items-center justify-between gap-4 py-3">
          <div className="min-w-0 flex-1">
            <div className="text-sm font-medium text-app-text">{t('forYou.settings.reset')}</div>
            <div className="text-xs text-app-muted">{t('forYou.settings.resetDesc')}</div>
          </div>
          <button
            type="button"
            onClick={() => void reset()}
            disabled={resetting}
            className="touch-target shrink-0 rounded-xl border border-app bg-app-panel-elevated px-4 text-sm font-medium text-app-text hover:border-app-strong disabled:opacity-60"
          >
            {t('forYou.settings.reset')}
          </button>
        </div>
      </div>
      {message && (
        <p role={message.kind === 'error' ? 'alert' : 'status'} className={`mt-2 text-sm ${message.kind === 'error' ? 'text-red-400' : 'text-app-muted'}`}>
          {message.text}
        </p>
      )}
    </section>
  )
}
