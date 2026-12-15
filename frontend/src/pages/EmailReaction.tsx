import { useEffect, useRef, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { answerFromEmail, reactFromEmail, reactionLinkFromHash, type EmailAnswer, type EmailReaction as Sent } from '../services/depositsApi'
import PageLoading from '../components/PageLoading'

/**
 * Landing of a pill in a club email: a reaction or a vote on a plongeon
 * (`/react#t=…&d=…&k=…`) or an answer for a session (`#t=…&o=…&k=…`).
 * Opening it sends the answer once the page is actually visible: mail
 * scanners and prerenders fetch links without running this, so they never
 * react for anyone. The link does not sign in; the app does that as usual.
 */
export default function EmailReaction() {
  const { t } = useTranslation()
  const hash = useLocation().hash
  const started = useRef('')
  const [state, setState] = useState<{ step: 'sending' } | { step: 'failed' } | { step: 'sent'; sent: Sent } | { step: 'answered'; answer: EmailAnswer }>({ step: 'sending' })

  useEffect(() => {
    const link = reactionLinkFromHash(hash)
    if (!link) { setState({ step: 'failed' }); return }
    const start = () => {
      if (document.visibilityState !== 'visible' || (document as Document & { prerendering?: boolean }).prerendering || started.current === hash) return
      started.current = hash
      if ('occurrenceId' in link) answerFromEmail(link).then((answer) => setState({ step: 'answered', answer }), () => setState({ step: 'failed' }))
      else reactFromEmail(link).then((sent) => setState({ step: 'sent', sent }), () => setState({ step: 'failed' }))
    }
    start()
    document.addEventListener('visibilitychange', start)
    document.addEventListener('prerenderingchange', start)
    return () => {
      document.removeEventListener('visibilitychange', start)
      document.removeEventListener('prerenderingchange', start)
    }
  }, [hash])

  return (
    <div className="flex min-h-screen items-center justify-center bg-app px-4 py-10">
      <div className="w-full max-w-[24rem] rounded-2xl border border-app bg-app-panel p-7 sm:p-8">
        <div className="mb-6 flex items-center gap-2.5">
          <img src="/icons/icon.svg" alt="" width={26} height={26} />
          <span className="text-base font-semibold tracking-tight text-app-text">Dive Analyser</span>
        </div>
        {state.step === 'sending' && <PageLoading message={t('common.loading')} />}
        {state.step === 'failed' && <p className="text-sm leading-6 text-app-muted">{t('emailReaction.failed')}</p>}
        {state.step === 'sent' && (
          <>
            <h1 className="text-2xl font-semibold tracking-tight text-app-text">{state.sent.label}</h1>
            <p className="mt-2 text-sm leading-6 text-app-muted">
              {state.sent.diver_name
                ? t('emailReaction.sentTo', { name: state.sent.diver_name, code: state.sent.dive_code })
                : t('emailReaction.sent', { code: state.sent.dive_code })}
            </p>
          </>
        )}
        {state.step === 'answered' && (
          <>
            <h1 className="text-2xl font-semibold tracking-tight text-app-text">
              {t(state.answer.state === 'interested' ? 'emailReaction.going' : 'emailReaction.notGoing')}
            </h1>
            <p className="mt-2 text-sm leading-6 text-app-muted">
              {state.answer.title}
              {state.answer.starts_at && ` · ${new Date(state.answer.starts_at).toLocaleString(undefined, { weekday: 'long', day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit' })}`}
            </p>
          </>
        )}
        {state.step !== 'sending' && (
          <Link to={state.step === 'answered' ? '/calendar' : '/dives'} className="app-btn-primary touch-target mt-6 inline-flex w-full items-center justify-center px-4 py-2.5 text-sm">
            {t('emailReaction.open')}
          </Link>
        )}
      </div>
    </div>
  )
}
