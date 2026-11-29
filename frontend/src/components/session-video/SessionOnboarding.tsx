import { useEffect, useRef, useState, type ReactNode } from 'react'
import { ArrowLeft, Bell, LogIn, ShieldCheck, UserPlus } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { api } from '../../services/api'
import { useAuth } from '../../contexts/AuthContext'
import { runSessionMutation } from '../../contexts/sessionMutex'
import './sessionVideo.css'

type Step = 'login' | 'account' | 'club' | 'group' | 'email'
type Group = { id: number; name: string; club_id: number; club: string }
const fieldClass = 'w-full border border-app bg-app-panel-elevated px-3 py-2.5 text-sm text-app-text placeholder:text-app-muted focus:outline-none focus:ring-1 focus:ring-app-accent'
const labelClass = 'mb-1 block text-xs font-medium uppercase tracking-wide text-app-muted'
const buttonClass = 'touch-target inline-flex w-full items-center justify-center gap-2 border border-app-strong bg-app-panel px-4 py-2.5 text-sm font-semibold text-app-text disabled:opacity-60'

/** Same panel, controls and spacing as Login/Invite; one decision per screen. */
function AccountPanel({ title, onBack, children }: { title: string; onBack?: () => void; children: ReactNode }) {
  const { t } = useTranslation()
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => { heading.current?.focus() }, [title])
  return <main className="session-auth flex items-center justify-center bg-app px-4 py-4">
    <section className="session-auth-panel w-full max-w-sm border border-app bg-app-panel p-8">
      <div className="mb-6 flex items-center justify-between gap-2">
        <div className="flex items-center gap-2"><ShieldCheck className="h-5 w-5 text-app-accent" aria-hidden /><span className="text-lg font-semibold text-app-text">Dive Analyser</span></div>
        {onBack && <button type="button" aria-label={t('sessionVideo.onboardingBack')} onClick={onBack} className="touch-target inline-flex items-center justify-center text-app-muted"><ArrowLeft size={20} /></button>}
      </div>
      <h1 ref={heading} tabIndex={-1} className="mb-6 text-xl font-semibold text-app-text focus:outline-none">{title}</h1>
      {children}
    </section>
  </main>
}

export default function SessionOnboarding({ shareId, initialStep, onBack, onComplete }: {
  shareId: string; initialStep: 'account' | 'login'; onBack: () => void; onComplete: (path: string) => void
}) {
  const { t } = useTranslation()
  const { refresh } = useAuth()
  const [step, setStep] = useState<Step>(initialStep)
  const [name, setName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [remember, setRemember] = useState(true)
  const [groups, setGroups] = useState<Group[]>([])
  const [clubs, setClubs] = useState<{ club_id: number; club: string }[]>([])
  const [clubsNext, setClubsNext] = useState<{ club: string; id: number } | null>(null)
  const [club, setClub] = useState('')
  const [group, setGroup] = useState('')
  const [emailEnabled, setEmailEnabled] = useState(true)
  const [destination, setDestination] = useState('')
  const [busy, setBusy] = useState(false)
  const [loadingGroups, setLoadingGroups] = useState(true)
  const [error, setError] = useState('')
  const alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  type ClubPage = { items: { club_id: number; club: string }[]; next_after: { club: string; id: number } | null }
  type GroupPage = { items: Group[]; next_after: { club: string; group: string; id: number } | null }
  const clubsAbort = useRef<AbortController | null>(null)
  const groupsAbort = useRef<AbortController | null>(null)
  useEffect(() => () => { clubsAbort.current?.abort(); groupsAbort.current?.abort() }, [])
  const loadClubs = async (after: { club: string; id: number } | null, append: boolean) => {
    clubsAbort.current?.abort()
    const ctrl = new AbortController()
    clubsAbort.current = ctrl
    setLoadingGroups(true)
    try {
      const params: Record<string, string | number> = after ? { after_club: after.club, after_id: after.id } : {}
      const { data } = await api.get<ClubPage>(`/api/v1/shared-dives/sessions/${shareId}/clubs`, { params, signal: ctrl.signal })
      if (!alive.current || ctrl.signal.aborted) return
      setClubs(current => (append ? [...current, ...data.items] : data.items))
      setClubsNext(data.next_after)
    } catch {
      if (alive.current && !ctrl.signal.aborted) setError(t('sessionVideo.onboardingGroupsError'))
    } finally {
      if (alive.current && clubsAbort.current === ctrl) { clubsAbort.current = null; setLoadingGroups(false) }
    }
  }
  useEffect(() => { void loadClubs(null, false) }, [shareId])
  useEffect(() => {
    if (!club) { setGroups([]); return }
    groupsAbort.current?.abort()
    const ctrl = new AbortController()
    groupsAbort.current = ctrl
    setLoadingGroups(true)
    ;(async () => {
      const all: Group[] = []
      let params: Record<string, string | number> = { club_id: club }
      for (;;) {
        const { data } = await api.get<GroupPage>(
          `/api/v1/shared-dives/sessions/${shareId}/groups`, { params, signal: ctrl.signal })
        all.push(...data.items)
        if (!data.next_after) break
        params = { club_id: club, after_club: data.next_after.club, after_group: data.next_after.group, after_id: data.next_after.id }
      }
      if (alive.current && !ctrl.signal.aborted) setGroups(all)
    })()
      .catch(() => { if (alive.current && !ctrl.signal.aborted) setError(t('sessionVideo.onboardingGroupsError')) })
      .finally(() => { if (alive.current && groupsAbort.current === ctrl) { groupsAbort.current = null; setLoadingGroups(false) } })
    return () => { ctrl.abort() }
  }, [shareId, club])
  const changeStep = (next: Step) => { setError(''); setStep(next) }
  const alert = error && <p role="alert" className="mb-4 text-sm text-red-400">{error}</p>

  async function login() {
    setBusy(true); setError('')
    try {
      const response = await runSessionMutation(() => fetch('/api/v1/auth/login', {
        method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email, password, remember_me: remember }),
      }))
      if (!response.ok) { if (alive.current) setError(t('login.invalidCredentials')); return }
      // The parent resolves the session link after the normal auth refresh.
      setPassword('')
      await refresh()
    } catch { if (alive.current) setError(t('login.networkError')) }
    finally { if (alive.current) setBusy(false) }
  }
  async function signup() {
    setBusy(true); setError('')
    try {
      const { data } = await runSessionMutation(() => api.post(`/api/v1/shared-dives/sessions/${shareId}/signup`, {
        display_name: name, email, password, group_id: Number(group), email_enabled: true,
      }))
      if (!alive.current) return
      setPassword(''); setDestination(data.path); changeStep('email')
    } catch { if (alive.current) setError(t('sessionVideo.onboardingSignupError')) }
    finally { if (alive.current) setBusy(false) }
  }

  if (step === 'email') return <AccountPanel title={t('sessionVideo.onboardingUpcoming')}>
    <label className="mb-6 flex cursor-pointer items-center gap-3 select-none">
      <input type="checkbox" className="h-4 w-4 shrink-0 accent-app-accent" checked={emailEnabled} disabled={busy}
        onChange={async event => {
          const enabled = event.target.checked
          setBusy(true); setError('')
          try { await api.put('/api/v1/session-preferences', { enabled }); if (alive.current) setEmailEnabled(enabled) }
          catch { if (alive.current) setError(t('sessionVideo.onboardingEmailError')) }
          finally { if (alive.current) setBusy(false) }
        }} />
      <span className="text-sm text-app-text">{t('sessionVideo.onboardingEmailPref')}</span>
    </label>
    {alert}
    <button className={buttonClass} disabled={busy} onClick={async () => {
      setBusy(true)
      try { await refresh(); onComplete(destination) }
      catch { if (alive.current) { setError(t('login.networkError')); setBusy(false) } }
    }}><Bell size={16} aria-hidden />{t('sessionVideo.onboardingOpen')}</button>
  </AccountPanel>

  if (step === 'club') return <AccountPanel title={t('sessionVideo.onboardingClubTitle')} onBack={() => changeStep('account')}>
    <form onSubmit={event => { event.preventDefault(); changeStep('group') }}>
      <select aria-label={t('sessionVideo.onboardingClub')} className={`${fieldClass} mb-6`} required value={club} disabled={loadingGroups}
        onChange={event => { setClub(event.target.value); setGroup('') }}>
        <option value="">{t('sessionVideo.onboardingChooseClub')}</option>
        {clubs.map(c => <option key={c.club_id} value={c.club_id}>{c.club}</option>)}
      </select>
      {clubsNext !== null && <button type="button" className="touch-target mb-6 border border-app px-3 text-sm" disabled={loadingGroups} onClick={() => void loadClubs(clubsNext, true)}>{t('sessionVideo.onboardingMoreClubs')}</button>}
      {alert}
      <button className={buttonClass} disabled={!club || loadingGroups}>{t('sessionVideo.onboardingContinue')}</button>
    </form>
  </AccountPanel>

  if (step === 'group') return <AccountPanel title={t('sessionVideo.onboardingGroupTitle')} onBack={() => changeStep('club')}>
    <form onSubmit={event => { event.preventDefault(); void signup() }}>
      <select aria-label={t('sessionVideo.onboardingGroup')} className={`${fieldClass} mb-6`} required value={group} onChange={event => setGroup(event.target.value)}>
        <option value="">{t('sessionVideo.onboardingChooseGroup')}</option>
        {groups.filter(item => String(item.club_id) === club).map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select>
      {alert}
      <button className={buttonClass} disabled={busy || !group}><UserPlus size={16} aria-hidden />{busy ? t('sessionVideo.onboardingCreating') : t('sessionVideo.onboardingAccount')}</button>
    </form>
  </AccountPanel>

  const isLogin = step === 'login'
  return <AccountPanel title={isLogin ? t('sessionVideo.signIn') : t('sessionVideo.onboardingAccount')} onBack={onBack}>
    <form onSubmit={event => { event.preventDefault(); if (isLogin) void login(); else changeStep('club') }}>
      {!isLogin && <div className="mb-4"><label htmlFor="session-name" className={labelClass}>{t('sessionVideo.onboardingName')}</label>
        <input id="session-name" className={fieldClass} autoComplete="name" required maxLength={100} value={name} onChange={event => setName(event.target.value)} /></div>}
      <div className="mb-4"><label htmlFor="session-email" className={labelClass}>{t('login.email')}</label>
        <input id="session-email" type="email" className={fieldClass} autoComplete="username" placeholder="you@example.com" required value={email} onChange={event => setEmail(event.target.value)} /></div>
      <div className="mb-4"><label htmlFor="session-password" className={labelClass}>{t('login.password')}</label>
        <input id="session-password" type="password" className={fieldClass} autoComplete={isLogin ? 'current-password' : 'new-password'} placeholder="••••••••••" minLength={isLogin ? 1 : 10} required value={password} onChange={event => setPassword(event.target.value)} /></div>
      {isLogin && <label className="mb-5 flex cursor-pointer items-center gap-2.5 select-none"><input type="checkbox" checked={remember} onChange={event => setRemember(event.target.checked)} className="h-4 w-4 accent-app-accent" /><span className="text-sm text-app-muted">{t('login.staySignedIn')}</span></label>}
      {alert}
      <button className={buttonClass} disabled={busy}>{isLogin && <LogIn size={16} aria-hidden />}{isLogin ? (busy ? t('login.signingIn') : t('sessionVideo.signIn')) : t('sessionVideo.onboardingContinue')}</button>
    </form>
    <button type="button" className="touch-target mt-5 block w-full text-center text-sm text-app-accent hover:underline" onClick={() => { setPassword(''); changeStep(isLogin ? 'account' : 'login') }}>{isLogin ? t('sessionVideo.createAccount') : t('sessionVideo.signIn')}</button>
  </AccountPanel>
}
