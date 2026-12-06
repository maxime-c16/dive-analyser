import React, { useEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Gift } from 'lucide-react'
import { useAuth } from '../contexts/AuthContext'
import { batchReviewPath, claimTokenFromHash, peekClaim, redeemClaim } from '../services/depositsApi'
import PageLoading from '../components/PageLoading'

/**
 * Public magic-link landing ("Récupérer mes plongeons").
 * The token lives in the URL fragment (`/claim#t=…`) so it never reaches
 * server logs; the preview POST never consumes it (email prefetchers) and
 * review links wait for an explicit button; save/download links redeem on
 * a visible landing and then open the owner-only batch download flow.
 */
export default function Claim() {
  const { t } = useTranslation()
  const location = useLocation()
  const token = claimTokenFromHash(location.hash)
  const download = new URLSearchParams(location.hash.slice(1)).get('action') === 'download'
  const started = useRef(false)
  const navigate = useNavigate()
  const { refresh } = useAuth()
  const [state, setState] = useState<'loading' | 'ready' | 'invalid'>('loading')
  const [pending, setPending] = useState(0)
  const [diverName, setDiverName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(false)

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
      await refresh({ sessionChanged: true })
      const path = batchReviewPath(data.batch_id, data.diver_id)
      navigate(download ? `${path}${path.includes('?') ? '&' : '?'}download=1` : path, { replace: true })
    } catch {
      setError(true)
    } finally {
      setBusy(false)
    }
  }

  useEffect(() => {
    if (!download || state !== 'ready' || started.current) return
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
  }, [download, state])

  return (
    <div className="flex min-h-screen items-center justify-center bg-app px-4">
      <div className="app-panel w-full max-w-md p-8 text-center">
        <Gift className="mx-auto h-10 w-10 text-app-accent" aria-hidden />
        <h1 className="mt-4 text-2xl font-semibold text-app-text">{t('claim.title')}</h1>
        {state === 'loading' && <PageLoading message={t('common.loading')} />}
        {state === 'invalid' && (
          <>
            <p className="mt-2 text-sm leading-6 text-app-muted">{t('claim.invalid')}</p>
            <Link to="/login" className="touch-target mt-6 inline-flex border border-app bg-app-panel-elevated px-4 py-2 text-sm text-app-text">
              {t('claim.backToLogin')}
            </Link>
          </>
        )}
        {state === 'ready' && (
          <>
            <p className="mt-2 text-sm leading-6 text-app-muted">
              {t(download ? 'downloads.claimReady' : 'claim.ready', { count: pending })}
            </p>
            {diverName && <p className="mt-1 text-sm font-medium text-app-text">{diverName}</p>}
            <button
              type="button"
              onClick={redeem}
              disabled={busy}
              className="touch-target mt-6 inline-flex w-full items-center justify-center bg-app-accent px-4 py-3 text-base font-semibold text-white disabled:opacity-60"
            >
              {busy ? t('claim.signingIn') : t(download ? 'downloads.saveDownload' : 'claim.cta')}
            </button>
            {error && <p className="mt-3 text-sm text-red-500">{t('claim.error')}</p>}
          </>
        )}
      </div>
    </div>
  )
}
