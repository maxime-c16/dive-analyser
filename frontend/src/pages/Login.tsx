import React, { useEffect, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { useAuth } from '../contexts/AuthContext'
import { runSessionMutation } from '../contexts/sessionMutex'
import { replaceDocument } from '../utils/documentNavigation'

export default function Login() {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [rememberMe, setRememberMe] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [registrationOpen, setRegistrationOpen] = useState(false)
  const { refresh } = useAuth()
  const location = useLocation()
  const { t } = useTranslation()
  const requested = new URLSearchParams(location.search).get('next')
  const from = requested?.startsWith('/') && !requested.startsWith('//') ? requested : (location.state as { from?: string })?.from ?? '/'

  useEffect(() => {
    fetch('/api/v1/auth/registration-status', { credentials: 'same-origin' })
      .then((res) => (res.ok ? res.json() : { registration_enabled: false }))
      .then((data) => setRegistrationOpen(Boolean(data.registration_enabled)))
      .catch(() => setRegistrationOpen(false))
  }, [])

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      // Wait for a pending logout before replacing the session cookie: a
      // login response racing a logout response leaves the fresh cookie
      // cleared by whichever response the browser applies last.
      const res = await runSessionMutation(() => fetch('/api/v1/auth/login', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email, password, remember_me: rememberMe }),
      }))
      if (!res.ok) {
        setError(t(res.status === 401 ? 'login.invalidCredentials' : 'login.networkError'))
        return
      }
      setPassword('')
      await refresh()
      // End sign-in with a full document load: password managers capture the
      // login form's values for the lifetime of the document, and a
      // client-side route change would keep them captured, re-offering
      // "save login" on every later in-app form submission. See
      // utils/documentNavigation.ts.
      replaceDocument(from)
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
        className="w-full max-w-[23rem] rounded-2xl border border-app bg-app-panel p-7 sm:p-8"
      >
        <div className="mb-6 flex items-center gap-2.5">
          <img src="/icons/icon.svg" alt="" width={26} height={26} />
          <span className="text-base font-semibold tracking-tight text-app-text">Dive Analyser</span>
        </div>

        <h1 className="mb-6 text-2xl font-semibold tracking-tight text-app-text">
          {t('login.title')}
        </h1>

        <label htmlFor="login-email" className="mb-1.5 block text-sm font-medium text-app-text">
          {t('login.email')}
        </label>
        <input
          id="login-email"
          type="email"
          value={email}
          onChange={e => setEmail(e.target.value)}
          placeholder={t('login.emailPlaceholder')}
          autoComplete="username"
          className="app-input mb-4 w-full text-sm placeholder:text-app-muted/70"
          required
        />

        <label htmlFor="login-password" className="mb-1.5 block text-sm font-medium text-app-text">
          {t('login.password')}
        </label>
        <input
          id="login-password"
          type="password"
          value={password}
          onChange={e => setPassword(e.target.value)}
          placeholder="••••••••"
          autoComplete="current-password"
          className="app-input mb-4 w-full text-sm placeholder:text-app-muted/70"
          required
        />

        <label className="mb-6 flex cursor-pointer items-center gap-2.5 select-none">
          <input
            type="checkbox"
            checked={rememberMe}
            onChange={e => setRememberMe(e.target.checked)}
            className="h-4 w-4 rounded border border-app-strong bg-app-panel-elevated"
          />
          <span className="text-sm text-app-muted">{t('login.staySignedIn')}</span>
        </label>

        {error && (
          <p role="alert" className="mb-4 rounded-lg border border-red-400/25 bg-red-500/10 px-3 py-2 text-sm text-red-300">
            {error}
          </p>
        )}

        <button
          type="submit"
          disabled={busy}
          className="app-btn-primary touch-target inline-flex w-full items-center justify-center px-4 py-2.5 text-sm disabled:opacity-60"
        >
          {busy ? t('login.signingIn') : t('login.submit')}
        </button>

        {registrationOpen && (
          <p className="mt-6 border-t border-app pt-4 text-center text-sm text-app-muted">
            {t('login.newHere')}{' '}
            <Link to="/register" className="inline-flex min-h-11 items-center px-1 font-medium text-app-accent hover:underline">
              {t('login.createDiverAccount')}
            </Link>
          </p>
        )}
      </form>
    </div>
  )
}
