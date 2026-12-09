import React, { useEffect, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { useAuth } from '../contexts/AuthContext'
import { replaceDocument } from '../utils/documentNavigation'
import SignupClubSelect from '../components/SignupClubSelect'
import PageLoading from '../components/PageLoading'
import {
  inviteTokenFromHash,
  peekInvite,
  registerWithInvite,
  type InviteRegistrationError,
} from '../services/inviteApi'

/**
 * Public invitation landing ("crée ton compte, tes plongeons t'attendent").
 *
 * The token lives in the URL fragment (`/invite#t=…`) so it never reaches
 * server logs; the preview POST never consumes it (email prefetchers) and
 * only the explicit submit creates the account and claims the diver.
 *
 * This is the one signup path that binds a REAL diver name: an administrator
 * minted the link for that specific diver, so the clips already tied to the
 * name become the new account's. Open registration (`/register`) keeps
 * minting collision-proof `member-<id>-<hex>` placeholders instead.
 */
export default function Invite() {
  const { t, i18n } = useTranslation()
  const location = useLocation()
  const token = inviteTokenFromHash(location.hash)
  const { refresh } = useAuth()

  const [state, setState] = useState<'loading' | 'ready' | 'invalid'>('loading')
  const [diverName, setDiverName] = useState('')
  const [expiresAt, setExpiresAt] = useState<string | null>(null)

  const [email, setEmail] = useState('')
  const [displayName, setDisplayName] = useState('')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [clubId, setClubId] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let live = true
    if (!token) {
      setState('invalid')
      return () => {
        live = false
      }
    }
    peekInvite(token)
      .then((data) => {
        if (!live) return
        setDiverName(data.diver_name ?? '')
        setExpiresAt(data.expires_at)
        setState('ready')
      })
      .catch(() => {
        if (live) setState('invalid')
      })
    return () => {
      live = false
    }
  }, [token])

  function messageFor(error: InviteRegistrationError): string {
    if (error.code === 'diver_claimed') return t('invite.errorClaimed')
    if (error.code === 'email_taken') return t('invite.errorExists')
    if (error.code === 'rate_limited') return t('invite.errorTooMany')
    if (error.code === 'club_unavailable') return t('invite.errorClub')
    if (error.code === 'link_invalid' || error.status === 404) return t('invite.errorLink')
    return t('invite.errorFailed')
  }

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError(null)
    if (password !== confirm) {
      setError(t('invite.errorMismatch'))
      return
    }
    if (password.length < 10) {
      setError(t('invite.errorTooShort'))
      return
    }
    setBusy(true)
    try {
      await registerWithInvite(token, {
        email,
        password,
        display_name: displayName || undefined,
        ...(clubId !== null ? { club_id: clubId } : {}),
      })
      setPassword('')
      setConfirm('')
      await refresh({ sessionChanged: true })
      // Same rule as Login/Register: a full document load after submitting
      // credentials drops the password manager's capture of this form.
      replaceDocument('/dives')
    } catch (reason) {
      setError(messageFor(reason as InviteRegistrationError))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-app px-4 py-10">
      <div className="w-full max-w-[24rem] rounded-2xl border border-app bg-app-panel p-7 sm:p-8">
        <div className="mb-5 flex items-center gap-2.5">
          <img src="/icons/icon.svg" alt="" width={26} height={26} />
          <span className="text-base font-semibold tracking-tight text-app-text">Dive Analyser</span>
        </div>

        {state === 'loading' && <PageLoading />}

        {state === 'invalid' && (
          <>
            <h1 className="text-2xl font-semibold tracking-tight text-app-text">{t('invite.title')}</h1>
            <p className="mt-2 text-sm leading-6 text-app-muted">{t('invite.invalid')}</p>
            <p className="mb-6 mt-2 text-sm leading-6 text-app-muted">
              {t('invite.invalidHint')}
            </p>
            <Link
              to="/login"
              className="app-btn-secondary touch-target inline-flex w-full items-center justify-center px-4 py-2.5 text-sm"
            >
              {t('invite.backToLogin')}
            </Link>
          </>
        )}

        {state === 'ready' && (
          <form onSubmit={submit}>
            <h1 className="text-2xl font-semibold tracking-tight text-app-text">
              {t('invite.title')}
            </h1>
            <p className="mt-2 text-sm leading-6 text-app-muted">
              {t('invite.subtitle')}{' '}
              <strong className="font-medium text-app-text">{diverName || t('invite.unknownDiver')}</strong>.
            </p>
            {expiresAt && (
              <p className="mt-1 text-xs tabular-nums text-app-muted">
                {t('invite.expiresOn', {
                  date: new Date(expiresAt).toLocaleDateString(i18n.language, { dateStyle: 'long' }),
                })}
              </p>
            )}

            <label htmlFor="invite-email" className="mb-1.5 mt-6 block text-sm font-medium text-app-text">
              {t('login.email')}
            </label>
            <input
              type="email"
              id="invite-email"
              value={email}
              onChange={e => setEmail(e.target.value)}
              placeholder={t('login.emailPlaceholder')}
              autoComplete="username"
              className="app-input mb-4 w-full text-sm placeholder:text-app-muted/70"
              required
            />

            <label htmlFor="invite-display-name" className="mb-1.5 block text-sm font-medium text-app-text">
              {t('register.displayName')}{' '}
              <span className="font-normal text-app-muted">({t('common.optional')})</span>
            </label>
            <input
              type="text"
              id="invite-display-name"
              value={displayName}
              onChange={e => setDisplayName(e.target.value)}
              placeholder="Alex"
              autoComplete="nickname"
              maxLength={120}
              className="app-input mb-4 w-full text-sm placeholder:text-app-muted/70"
            />

            <label htmlFor="invite-password" className="mb-1.5 block text-sm font-medium text-app-text">
              {t('login.password')}{' '}
              <span className="font-normal text-app-muted">
                (10+ {t('common.characters')})
              </span>
            </label>
            <input
              type="password"
              id="invite-password"
              value={password}
              onChange={e => setPassword(e.target.value)}
              placeholder="••••••••••"
              autoComplete="new-password"
              minLength={10}
              className="app-input mb-4 w-full text-sm placeholder:text-app-muted/70"
              required
            />

            <label htmlFor="invite-confirm" className="mb-1.5 block text-sm font-medium text-app-text">
              {t('register.confirmPassword')}
            </label>
            <input
              type="password"
              id="invite-confirm"
              value={confirm}
              onChange={e => setConfirm(e.target.value)}
              placeholder="••••••••••"
              autoComplete="new-password"
              className="app-input mb-4 w-full text-sm placeholder:text-app-muted/70"
              required
            />

            <SignupClubSelect id="invite-club" value={clubId} onChange={setClubId} />

            {error && <p role="alert" className="mb-4 rounded-lg border border-red-400/25 bg-red-500/10 px-3 py-2 text-sm text-red-300">{error}</p>}

            <button
              type="submit"
              disabled={busy}
              className="app-btn-primary touch-target mt-1 inline-flex w-full items-center justify-center px-4 py-2.5 text-sm disabled:opacity-60"
            >
              {busy ? t('invite.creating') : t('invite.submit')}
            </button>

            <p className="mt-6 border-t border-app pt-4 text-center text-sm text-app-muted">
              {t('register.alreadyHaveAccount')}{' '}
              <Link to="/login" className="inline-flex min-h-11 items-center px-1 font-medium text-app-accent hover:underline">
                {t('login.submit')}
              </Link>
            </p>
          </form>
        )}
      </div>
    </div>
  )
}
