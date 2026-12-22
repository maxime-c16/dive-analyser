import React, { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { CheckCheck } from 'lucide-react'
import { useAuth } from '../contexts/AuthContext'
import { claimTokenFromHash, peekClaim, redeemClaim, type RedeemedClaim } from '../services/depositsApi'
import { clearLibraryCache } from '../services/libraryCache'
import { clearIntentData } from '../services/intentCache'
import BatchDownload from '../components/BatchDownload'
import PageLoading from '../components/PageLoading'

/**
 * Public magic-link landing ("Récupérer mes plongeons").
 * The token lives in the URL fragment (`/claim#t=…`) so it never reaches
 * server logs, and the preview POST never consumes it (email prefetchers).
 * Opening the link is the claim: once the page is actually visible it signs
 * the recipient in and accepts the diver's clips into their library; the
 * download link then also downloads them. Background tabs and prerenders
 * wait, and the button stays as a fallback.
 */
export default function Claim() {
  const location = useLocation()
  const token = claimTokenFromHash(location.hash)
  const download = new URLSearchParams(location.hash.slice(1)).get('action') === 'download'
  // A new link opened in the same tab is a new claim: start from scratch.
  return <ClaimLink key={token} token={token} download={download} />
}

type ClaimState =
  | { step: 'loading' }
  | { step: 'invalid' }
  | { step: 'ready'; diverName: string; pending: number; busy: boolean; error: boolean }
  | { step: 'claimed'; diverName: string; result: RedeemedClaim; downloading: boolean }

function ClaimLink({ token, download }: { token: string; download: boolean }) {
  const { t } = useTranslation()
  const { user, refresh } = useAuth()
  const location = useLocation()
  const started = useRef(false)
  const [state, setState] = useState<ClaimState>(() => (token ? { step: 'loading' } : { step: 'invalid' }))

  useEffect(() => {
    if (!token) return
    let live = true
    peekClaim(token)
      .then((data) => {
        if (live) setState({ step: 'ready', diverName: data.diver_name ?? '', pending: data.pending, busy: false, error: false })
      })
      .catch(() => {
        if (live) setState({ step: 'invalid' })
      })
    return () => {
      live = false
    }
  }, [token])

  const redeem = useCallback(async () => {
    started.current = true
    setState((s) => (s.step === 'ready' ? { ...s, busy: true, error: false } : s))
    try {
      const result = await redeemClaim(token)
      // Newly accepted clips must show up in a library visited earlier.
      clearLibraryCache()
      clearIntentData()
      await refresh({ sessionChanged: true })
      setState((s) => (s.step === 'ready'
        ? { step: 'claimed', diverName: s.diverName, result, downloading: download && result.accepted > 0 }
        : s))
    } catch {
      setState((s) => (s.step === 'ready' ? { ...s, busy: false, error: true } : s))
    }
  }, [token, download, refresh])

  const ready = state.step === 'ready'
  useEffect(() => {
    if (!ready || started.current) return
    // Background tabs and browser prerenders must not consume magic links.
    const start = () => {
      if (document.visibilityState !== 'visible' || (document as Document & { prerendering?: boolean }).prerendering || started.current) return
      void redeem()
    }
    start()
    document.addEventListener('visibilitychange', start)
    document.addEventListener('prerenderingchange', start)
    return () => {
      document.removeEventListener('visibilitychange', start)
      document.removeEventListener('prerenderingchange', start)
    }
  }, [ready, redeem])

  if (state.step === 'claimed' && state.downloading && state.result.diver_id !== null && state.result.claimed_at) {
    return (
      <div className="min-h-screen bg-app px-4 py-10">
        <BatchDownload diverId={state.result.diver_id} claimedAt={state.result.claimed_at} />
      </div>
    )
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-app px-4 py-10">
      <div className="w-full max-w-[24rem] rounded-2xl border border-app bg-app-panel p-7 sm:p-8">
        <div className="mb-6 flex items-center gap-2.5">
          <img src="/icons/icon.svg" alt="" width={26} height={26} />
          <span className="text-base font-semibold tracking-tight text-app-text">Dive Analyser</span>
        </div>
        <h1 className="text-2xl font-semibold tracking-tight text-app-text">{t('claim.title')}</h1>
        {state.step === 'loading' && <PageLoading message={t('common.loading')} />}
        {state.step === 'invalid' && (
          <>
            <p className="mt-2 text-sm leading-6 text-app-muted">{t(user ? 'claim.invalid' : 'claim.invalidSignedOut')}</p>
            {/* A used link still opens for its own member: signing in comes back to
                it. Router state, so the token never reaches a query string. */}
            <Link
              to={user ? '/dives' : '/login'}
              state={user || !token ? undefined : { from: location.pathname + location.hash }}
              className="app-btn-primary touch-target mt-6 inline-flex w-full items-center justify-center px-4 py-2.5 text-sm"
            >
              {t(user ? 'claim.openLibrary' : 'claim.signIn')}
            </Link>
          </>
        )}
        {state.step === 'claimed' && (
          <>
            <p className="mt-3 flex items-start gap-2 text-sm leading-6 text-app-text" role="status">
              <CheckCheck className="mt-0.5 h-5 w-5 shrink-0 text-app-accent" aria-hidden />
              {state.result.accepted > 0 ? t(state.result.reopened ? 'claim.reopened' : 'claim.claimed', { count: state.result.accepted }) : t('claim.nothingLeft')}
            </p>
            {state.diverName && <p className="mt-2 text-base font-semibold text-app-text">{state.diverName}</p>}
            <Link to="/dives" className="app-btn-primary touch-target mt-6 inline-flex w-full items-center justify-center px-4 py-2.5 text-sm">
              {t('claim.openLibrary')}
            </Link>
            {state.result.accepted > 0 && state.result.diver_id !== null && state.result.claimed_at && (
              <button
                type="button"
                onClick={() => setState((s) => (s.step === 'claimed' ? { ...s, downloading: true } : s))}
                className="app-btn-secondary touch-target mt-3 inline-flex w-full items-center justify-center px-4 py-2.5 text-sm"
              >
                {t('claim.downloadVideos')}
              </button>
            )}
          </>
        )}
        {state.step === 'ready' && (
          <>
            <p className="mt-2 text-sm leading-6 text-app-muted">
              {t(download ? 'downloads.claimReady' : 'claim.ready', { count: state.pending })}
            </p>
            {state.diverName && <p className="mt-2 text-base font-semibold text-app-text">{state.diverName}</p>}
            <button
              type="button"
              onClick={redeem}
              disabled={state.busy}
              className="app-btn-primary touch-target mt-6 inline-flex w-full items-center justify-center px-4 py-2.5 text-sm disabled:opacity-60"
            >
              {state.busy ? t('claim.signingIn') : t(download ? 'downloads.saveDownload' : 'claim.cta')}
            </button>
            {state.error && <p role="alert" className="mt-3 rounded-lg border border-red-400/25 bg-red-500/10 px-3 py-2 text-sm text-red-300">{t('claim.error')}</p>}
          </>
        )}
      </div>
    </div>
  )
}
