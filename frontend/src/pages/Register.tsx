import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { useAuth } from '../contexts/AuthContext'
import { runSessionMutation } from '../contexts/sessionMutex'
import { replaceDocument } from '../utils/documentNavigation'
import SignupClubSelect from '../components/SignupClubSelect'

export default function Register() {
  const [email, setEmail] = useState('')
  const [displayName, setDisplayName] = useState('')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [inviteCode, setInviteCode] = useState('')
  const [clubId, setClubId] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState<boolean | null>(null)
  const { refresh } = useAuth()
  const { t } = useTranslation()

  useEffect(() => {
    fetch('/api/v1/auth/registration-status', { credentials: 'same-origin' })
      .then((res) => (res.ok ? res.json() : { registration_enabled: false }))
      .then((data) => setOpen(Boolean(data.registration_enabled)))
      .catch(() => setOpen(false))
  }, [])

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError(null)
    if (password !== confirm) {
      setError(t('register.errorMismatch'))
      return
    }
    if (password.length < 10) {
      setError(t('register.errorTooShort'))
      return
    }
    setBusy(true)
    try {
      // Same ordering guarantee as login: never race a pending logout.
      const res = await runSessionMutation(() => fetch('/api/v1/auth/register', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          email,
          password,
          display_name: displayName || undefined,
          invite_code: inviteCode,
          ...(clubId !== null ? { club_id: clubId } : {}),
        }),
      }))
      if (!res.ok) {
        if (res.status === 403) setError(t('register.errorInvite'))
        else if (res.status === 409) setError(t('register.errorExists'))
        else if (res.status === 429) setError(t('register.errorTooMany'))
        else if (res.status === 422 && (await res.json().catch(() => null))?.detail?.code === 'club_unavailable') setError(t('register.errorClub'))
        else setError(t('register.errorFailed'))
        return
      }
      setPassword('')
      setConfirm('')
      setInviteCode('')
      await refresh()
      // Same rule as Login: a full document load after submitting credentials
      // drops the password manager's capture of the registration form.
      replaceDocument('/dives')
    } catch {
      setError(t('login.networkError'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-app px-4 py-10">
      <form
        onSubmit={submit}
        className="w-full max-w-[24rem] rounded-2xl border border-app bg-app-panel p-7 sm:p-8"
      >
        <div className="mb-5 flex items-center gap-2.5">
          <img src="/icons/icon.svg" alt="" width={26} height={26} />
          <span className="text-base font-semibold tracking-tight text-app-text">Dive Analyser</span>
        </div>
        <h1 className="text-2xl font-semibold tracking-tight text-app-text">
          {t('register.submit')}
        </h1>
        <p className="mb-6 mt-1 text-sm text-app-muted">
          {t('register.subtitle')}
        </p>

        {open === false && (
          <p className="mb-4 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-sm text-amber-200">
            {t('register.closed')}
          </p>
        )}

        <label htmlFor="register-email" className="mb-1.5 block text-sm font-medium text-app-text">
          {t('login.email')}
        </label>
        <input
          id="register-email"
          type="email"
          value={email}
          onChange={e => setEmail(e.target.value)}
          placeholder={t('login.emailPlaceholder')}
          autoComplete="username"
          className="app-input mb-4 w-full text-sm placeholder:text-app-muted/70"
          required
        />

        <label htmlFor="register-name" className="mb-1.5 block text-sm font-medium text-app-text">
          {t('register.displayName')} <span className="font-normal text-app-muted">({t('common.optional')})</span>
        </label>
        <input
          id="register-name"
          type="text"
          value={displayName}
          onChange={e => setDisplayName(e.target.value)}
          placeholder="Alex"
          autoComplete="nickname"
          maxLength={120}
          className="app-input mb-4 w-full text-sm placeholder:text-app-muted/70"
        />

        <label htmlFor="register-password" className="mb-1.5 block text-sm font-medium text-app-text">
          {t('login.password')} <span className="font-normal text-app-muted">(10+ {t('common.characters')})</span>
        </label>
        <input
          id="register-password"
          type="password"
          value={password}
          onChange={e => setPassword(e.target.value)}
          placeholder="••••••••••"
          autoComplete="new-password"
          minLength={10}
          className="app-input mb-4 w-full text-sm placeholder:text-app-muted/70"
          required
        />

        <label htmlFor="register-confirm" className="mb-1.5 block text-sm font-medium text-app-text">
          {t('register.confirmPassword')}
        </label>
        <input
          id="register-confirm"
          type="password"
          value={confirm}
          onChange={e => setConfirm(e.target.value)}
          placeholder="••••••••••"
          autoComplete="new-password"
          className="app-input mb-4 w-full text-sm placeholder:text-app-muted/70"
          required
        />

        <label htmlFor="register-invite" className="mb-1.5 block text-sm font-medium text-app-text">
          {t('register.inviteCode')}
        </label>
        <input
          id="register-invite"
          type="text"
          value={inviteCode}
          onChange={e => setInviteCode(e.target.value)}
          placeholder={t('register.invitePlaceholder')}
          autoComplete="off"
          className="app-input mb-4 w-full bg-app-panel-elevated text-sm placeholder:text-app-muted/70"
          required
        />

        <SignupClubSelect id="register-club" value={clubId} onChange={setClubId} />

        {error && (
          <p role="alert" className="mb-4 rounded-lg border border-red-400/25 bg-red-500/10 px-3 py-2 text-sm text-red-300">
            {error}
          </p>
        )}

        <button
          type="submit"
          disabled={busy || open === false}
          className="app-btn-primary touch-target mt-1 inline-flex w-full items-center justify-center px-4 py-2.5 text-sm disabled:opacity-60"
        >
          {busy ? t('register.creating') : t('register.submit')}
        </button>

        <p className="mt-6 border-t border-app pt-4 text-center text-sm text-app-muted">
          {t('register.alreadyHaveAccount')}{' '}
          <Link to="/login" className="inline-flex min-h-11 items-center px-1 font-medium text-app-accent hover:underline">
            {t('login.submit')}
          </Link>
        </p>
      </form>
    </div>
  )
}
