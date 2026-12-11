import React, { useEffect, useRef, useState } from 'react'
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
  const { t } = useTranslation()
  const location = useLocation()
  const token = claimTokenFromHash(location.hash)
  const download = new URLSearchParams(location.hash.slice(1)).get('action') === 'download'
  const started = useRef(false)
  const { refresh } = useAuth()
  const [state, setState] = useState<'loading' | 'ready' | 'invalid'>('loading')
  const [pending, setPending] = useState(0)
  const [diverName, setDiverName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(false)
  const [claimed, setClaimed] = useState<RedeemedClaim | null>(null)
  const [downloading, setDownloading] = useState(false)

  useEffect(() => {
    let live = true
    if (!token) {
      setState('invalid')
      return () => {
        live = false
      }
    }
    peekClaim(token)
      .then((data) => {
        if (!live) return
        setDiverName(data.diver_name ?? '')
        setPending(data.pending)
        setState('ready')
      })
      .catch(() => {
        if (live) setState('invalid')
      })
    return () => {
      live = false
    }
  }, [token])

  const redeem = async () => {
    setBusy(true)
    setError(false)
    try {
      const data = await redeemClaim(token)
      // Newly accepted clips must show up in a library visited earlier.
      clearLibraryCache()
      clearIntentData()
      await refresh({ sessionChanged: true })
      setClaimed(data)
      setDownloading(download && data.accepted > 0)
    } catch {
      setError(true)
    } finally {
      setBusy(false)
    }
  }

  useEffect(() => {
    if (state !== 'ready' || started.current) return
    // Background tabs and browser prerenders must not consume magic links.
    const start = () => {
      if (document.visibilityState !== 'visible' || (document as Document & { prerendering?: boolean }).prerendering || started.current) return
      started.current = true
      void redeem()
    }
    start()
    document.addEventListener('visibilitychange', start)
    document.addEventListener('prerenderingchange', start)
    return () => {
      document.removeEventListener('visibilitychange', start)
      document.removeEventListener('prerenderingchange', start)
    }
  }, [state])

  if (claimed && downloading && claimed.diver_id !== null && claimed.claimed_at) {
    return (
      <div className="min-h-screen bg-app px-4 py-10">
        <BatchDownload diverId={claimed.diver_id} claimedAt={claimed.claimed_at} />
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
        {state === 'loading' && <PageLoading message={t('common.loading')} />}
        {state === 'invalid' && (
          <>
            <p className="mt-2 text-sm leading-6 text-app-muted">{t('claim.invalid')}</p>
            <Link to="/login" className="app-btn-secondary touch-target mt-6 inline-flex w-full items-center justify-center px-4 py-2.5 text-sm">
              {t('claim.backToLogin')}
            </Link>
          </>
        )}
        {state === 'ready' && claimed && (
          <>
            <p className="mt-3 flex items-start gap-2 text-sm leading-6 text-app-text" role="status">
              <CheckCheck className="mt-0.5 h-5 w-5 shrink-0 text-app-accent" aria-hidden />
              {claimed.accepted > 0 ? t('claim.claimed', { count: claimed.accepted }) : t('claim.nothingLeft')}
            </p>
            {diverName && <p className="mt-2 text-base font-semibold text-app-text">{diverName}</p>}
            <Link to="/dives" className="app-btn-primary touch-target mt-6 inline-flex w-full items-center justify-center px-4 py-2.5 text-sm">
              {t('claim.openLibrary')}
            </Link>
            {claimed.accepted > 0 && claimed.diver_id !== null && claimed.claimed_at && (
              <button
                type="button"
                onClick={() => setDownloading(true)}
                className="app-btn-secondary touch-target mt-3 inline-flex w-full items-center justify-center px-4 py-2.5 text-sm"
              >
                {t('claim.downloadVideos')}
              </button>
            )}
          </>
        )}
        {state === 'ready' && !claimed && (
          <>
            <p className="mt-2 text-sm leading-6 text-app-muted">
              {t(download ? 'downloads.claimReady' : 'claim.ready', { count: pending })}
            </p>
            {diverName && <p className="mt-2 text-base font-semibold text-app-text">{diverName}</p>}
            <button
              type="button"
              onClick={redeem}
              disabled={busy}
              className="app-btn-primary touch-target mt-6 inline-flex w-full items-center justify-center px-4 py-2.5 text-sm disabled:opacity-60"
            >
              {busy ? t('claim.signingIn') : t(download ? 'downloads.saveDownload' : 'claim.cta')}
            </button>
            {error && <p role="alert" className="mt-3 rounded-lg border border-red-400/25 bg-red-500/10 px-3 py-2 text-sm text-red-300">{t('claim.error')}</p>}
          </>
        )}
      </div>
    </div>
  )
}
