import React, { useEffect, useState } from 'react'
import ConfirmDialog from '../workspace/ConfirmDialog'
import Toast from '../workspace/Toast'
import { useTranslation } from 'react-i18next'
import { getFeedPreferences, resetFeedHistory, setFeedPreferences } from '../../services/reelsFeedApi'

type Props = {
  /** Account's shared switch (see Account). */
  Toggle: React.ComponentType<{ checked: boolean; onChange: () => void; label: string; disabled?: boolean; busy?: boolean }>
}

/** Account → For You: keep my dives out of recommendations, and forget what the feed learned. */
export default function ForYouSettings({ Toggle }: Props) {
  const { t } = useTranslation()
  const [recommendMine, setRecommendMine] = useState(true)
  const [attempt, setAttempt] = useState(0)
  const [loaded, setLoaded] = useState(false)
  const [saving, setSaving] = useState(false)
  const [resetting, setResetting] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [message, setMessage] = useState<{ kind: 'ok' | 'error'; text: string; row?: 'toggle' | 'reset' } | null>(null)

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
  }, [t, attempt])

  const toggle = async () => {
    const next = !recommendMine
    setSaving(true)
    setMessage(null)
    setRecommendMine(next)
    try {
      setRecommendMine((await setFeedPreferences({ recommend_my_dives: next })).recommend_my_dives)
    } catch {
      setRecommendMine(!next)
      setMessage({ kind: 'error', text: t('forYou.settings.saveError'), row: 'toggle' })
    } finally {
      setSaving(false)
    }
  }

  const reset = async () => {
    setResetting(true)
    setMessage(null)
    try {
      await resetFeedHistory()
      setMessage({ kind: 'ok', text: t('forYou.settings.resetDone') })
    } catch {
      setMessage({ kind: 'error', text: t('forYou.settings.saveError'), row: 'reset' })
    } finally {
      setResetting(false)
      setConfirming(false)
    }
  }

  return (
    <section aria-labelledby="for-you-settings" className="pref-group">
      <h2 id="for-you-settings" className="pref-pane-title">{t('forYou.title')}</h2>
      <p className="ws-lede">{t('forYou.settings.intro')}</p>
      <div className="pref-row">
        <div>
          <b>{t('forYou.settings.recommendMine')}</b>
          {message?.row === 'toggle' ? <small className="pref-row-error" role="alert">{message.text}</small> : <small>{t('forYou.settings.recommendMineDesc')}</small>}
        </div>
        <Toggle
          checked={recommendMine}
          onChange={() => void toggle()}
          label={t('forYou.settings.recommendMine')}
          disabled={!loaded || resetting}
          busy={saving}
        />
      </div>
      <div className="pref-row">
        <div>
          <b>{t('forYou.settings.reset')}</b>
          {message?.row === 'reset' ? <small className="pref-row-error" role="alert">{message.text}</small> : <small>{t('forYou.settings.resetDesc')}</small>}
        </div>
        <button type="button" onClick={() => setConfirming(true)} disabled={resetting || saving} className="ws-btn" aria-label={t('forYou.settings.reset')}>
          {resetting ? t('common.working') : t('forYou.settings.resetAction')}
        </button>
      </div>
      <Toast message={message?.kind === 'ok' ? message.text : ''} onDone={() => setMessage(null)} />
      {message?.kind === 'error' && !message.row && (
        <p role="alert" className="ws-notice is-error">
          {message.text}
          {!loaded && <button type="button" onClick={() => { setMessage(null); setAttempt(n => n + 1) }}>{t('common.retry')}</button>}
        </p>
      )}
      {confirming && <ConfirmDialog title={t('forYou.settings.reset')} confirmLabel={t('forYou.settings.resetAction')} danger busy={resetting}
        onCancel={() => setConfirming(false)} onConfirm={() => void reset()}>
        <p>{t('forYou.settings.resetConfirm')}</p>
      </ConfirmDialog>}
    </section>
  )
}
