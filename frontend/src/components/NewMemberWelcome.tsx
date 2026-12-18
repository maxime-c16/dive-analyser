import { useState } from 'react'
import { Link } from 'react-router-dom'
import { ChevronRight, X } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { useAuth, type AuthUser } from '../contexts/AuthContext'

const WINDOW_DAYS = 14
const DAY = 24 * 60 * 60 * 1000

export function welcomeKey(accountId: number) {
  return `dive-analyser:new-member-welcome:v1:${accountId}`
}

/** New, non-admin accounts see the card for their first two weeks until they close it. */
export function isNewMember(user: AuthUser | null, now = Date.now()): boolean {
  if (!user || user.is_admin || !user.created_at) return false
  const joined = Date.parse(user.created_at)
  return Number.isFinite(joined) && now - joined < WINDOW_DAYS * DAY
}

function dismissed(accountId: number) {
  try { return localStorage.getItem(welcomeKey(accountId)) === '1' } catch { return false }
}

export default function NewMemberWelcome() {
  const { user } = useAuth()
  const { t } = useTranslation()
  const [closed, setClosed] = useState(() => !user || dismissed(user.user_id))
  if (!user || closed || !isNewMember(user)) return null

  const close = () => {
    try { localStorage.setItem(welcomeKey(user.user_id), '1') } catch { /* Hide for this visit anyway. */ }
    setClosed(true)
  }
  const steps = [
    { to: '/dives/for-you', label: t('newMemberWelcome.stepWatch') },
    { to: '/dives?scope=self', label: t('newMemberWelcome.stepOwn') },
    { to: '/account', label: t('newMemberWelcome.stepProfile') },
  ]

  return (
    <section
      aria-labelledby="new-member-welcome-title"
      className="mt-3 rounded-xl border border-app bg-app-panel p-4 sm:p-5"
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 id="new-member-welcome-title" className="text-base font-semibold text-app-text">
            {t('newMemberWelcome.title')}
          </h2>
        </div>
        <button
          type="button"
          onClick={close}
          aria-label={t('newMemberWelcome.dismiss')}
          className="touch-target -mr-2 -mt-2 inline-flex shrink-0 items-center justify-center rounded-lg text-app-muted hover:text-app-text"
        >
          <X className="h-4 w-4" aria-hidden />
        </button>
      </div>
      <ol className="mt-3 grid gap-2 lg:grid-cols-3">
        {steps.map((step, index) => (
          <li key={step.to}>
            <Link
              to={step.to}
              className="flex min-h-11 items-center gap-3 rounded-lg border border-app px-3 py-2 text-sm text-app-text transition-colors hover:border-app-strong"
            >
              <span className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-[var(--app-hover)] text-xs font-semibold text-app-accent" aria-hidden>
                {index + 1}
              </span>
              <span className="min-w-0 flex-1">{step.label}</span>
              <ChevronRight className="h-4 w-4 shrink-0 text-app-muted" aria-hidden />
            </Link>
          </li>
        ))}
      </ol>
      <div className="mt-2">
        <button
          type="button"
          onClick={close}
          className="inline-flex min-h-11 items-center text-sm font-medium text-app-muted hover:text-app-text sm:min-h-9"
        >
          {t('newMemberWelcome.done')}
        </button>
      </div>
    </section>
  )
}
