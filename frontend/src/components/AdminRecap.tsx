import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import i18n from '../i18n'
import { ChevronLeft, ChevronRight, Loader2 } from 'lucide-react'
import { getMonthlyRecap, type MonthlyRecap } from '../services/adminRecapApi'
import SkeletonRows from './workspace/SkeletonRows'

const FIRSTS = ['first_perfect', 'first_height', 'first_success', 'first_dive']
const EMAILS = ['club', 'session', 'batch', 'invite', 'calendar']

export function shiftMonth(month: string, by: number): string {
  const [year, number] = month.split('-').map(Number)
  const at = new Date(Date.UTC(year, number - 1 + by, 1))
  return `${at.getUTCFullYear()}-${String(at.getUTCMonth() + 1).padStart(2, '0')}`
}

function monthName(month: string) {
  const [year, number] = month.split('-').map(Number)
  return new Date(Date.UTC(year, number - 1, 1)).toLocaleDateString(i18n.language, { month: 'long', year: 'numeric', timeZone: 'UTC' })
}

function Change({ now, before }: { now: number; before: number }) {
  const delta = now - before
  if (!delta) return null
  return <span className={delta > 0 ? 'is-ok' : 'is-warn'}>{delta > 0 ? '+' : ''}{delta}</span>
}

function Figure({ label, now, before, note }: { label: string; now: number; before?: number; note?: string }) {
  return <div className="admin-figure">
    <b>{now.toLocaleString(i18n.language)}{before !== undefined && <i><Change now={now} before={before} /></i>}</b>
    <span>{label}</span>
    {note && <small>{note}</small>}
  </div>
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return <section className="admin-block">
    <h3>{title}</h3>
    <div className="admin-stats">{children}</div>
  </section>
}

/** Administration > Recap: the monthly recap email's figures, month by month. */
export default function AdminRecap({ month, onMonth }: { month: string | null; onMonth: (month: string) => void }) {
  const { t } = useTranslation()
  const r = (key: string, options?: Record<string, unknown>) => t(`admin.recap.${key}`, options)
  const [data, setData] = useState<MonthlyRecap | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  useEffect(() => {
    let live = true
    // The month switcher and the last figures stay in place while the next month loads.
    setLoading(true)
    setError(null)
    getMonthlyRecap(month ?? undefined)
      .then(recap => { if (live) setData(recap) })
      .catch(() => { if (live) setError(t('admin.recap.loadError')) })
      .finally(() => { if (live) setLoading(false) })
    return () => { live = false }
  }, [month, attempt, t])

  const thisMonth = new Date().toISOString().slice(0, 7)  // not over yet: the recap stops at last month
  const dataMonth = data?.current.month.slice(0, 7)
  const asked = month ?? dataMonth ?? shiftMonth(thisMonth, -1)
  // While another month loads, the title keeps naming the month whose figures are on screen.
  const stale = (loading || !!error) && !!dataMonth && dataMonth !== asked
  const shown = stale ? dataMonth : asked
  const switcher = <div className="admin-month">
    <button type="button" className="ws-btn is-icon" aria-label={r('previousMonth')} onClick={() => onMonth(shiftMonth(asked, -1))}><ChevronLeft size={18} aria-hidden /></button>
    <h2>{monthName(shown)}</h2>
    <button type="button" className="ws-btn is-icon" aria-label={r('nextMonth')} disabled={shiftMonth(asked, 1) >= thisMonth} onClick={() => onMonth(shiftMonth(asked, 1))}><ChevronRight size={18} aria-hidden /></button>
    {stale && error ? null : stale ? <span role="status"><Loader2 size={15} className="animate-spin" aria-hidden /> {r('loadingMonth', { month: monthName(asked) })}</span>
      : data && !loading && <span>{r('compared', { month: monthName(data.previous.month.slice(0, 7)) })}</span>}
  </div>
  // A month that fails to load is named in the error; the figures already on screen stay under their own month.
  const failure = error && <p role="alert" className="ws-notice is-error">{dataMonth && dataMonth !== asked ? r('loadErrorMonth', { month: monthName(asked) }) : error} <button type="button" onClick={() => setAttempt(n => n + 1)}>{t('common.retry')}</button></p>
  if (!data) return <div className="admin-recap">
    {switcher}
    {failure || <SkeletonRows count={4} height={72} avatar={0} />}
  </div>
  const { current: now, previous: before } = data
  const weekly = now.members.weekly_active
  const top = Math.max(1, ...weekly)
  const social = (['reactions', 'likes', 'comments', 'messages'] as const)

  return <div className="admin-recap" aria-busy={loading}>
    {switcher}
    {failure}

    <Section title={r('members')}>
      <Figure label={r('accounts')} now={now.members.accounts} before={before.members.accounts} />
      <Figure label={r('newAccounts')} now={now.members.new} before={before.members.new} />
      <Figure label={r('active')} now={now.members.active} before={before.members.active} />
      <div className="admin-figure">
        <span>{r('activePerWeek')}</span>
        <div className="mt-2 flex h-16 items-end gap-2" role="img" aria-label={r('activePerWeekAria', { values: weekly.join(', ') })}>
          {weekly.map((value, index) => <div key={index} className="flex flex-1 flex-col items-center gap-1">
            <span className="text-xs text-app-text">{value}</span>
            <div className="w-full rounded-sm bg-[var(--app-accent)]" style={{ height: `${Math.max(4, (value / top) * 40)}px` }} />
          </div>)}
        </div>
      </div>
    </Section>
    {now.members.dormant.length > 0 && <p className="ws-lede">{r('dormant', { count: now.members.dormant.length, names: now.members.dormant.join(', ') })}</p>}

    <Section title={r('dives')}>
      <Figure label={r('clips')} now={now.content.clips} before={before.content.clips} />
      <Figure label={r('triaged')} now={now.content.triaged} before={before.content.triaged} />
      <Figure label={r('synchro')} now={now.content.synchro_reviewed} before={before.content.synchro_reviewed} />
      <Figure label={r('firsts')} now={now.content.moments} before={before.content.moments}
        note={Object.entries(now.content.moment_kinds).sort((a, b) => b[1] - a[1]).map(([kind, count]) => `${FIRSTS.includes(kind) ? r(`first.${kind}`) : kind} ${count}`).join(' · ')} />
    </Section>

    <Section title={r('clubLife')}>
      {social.map(key => <Figure key={key} label={r(`social.${key}`)} now={now.social[key].count} before={before.social[key].count}
        note={now.social[key].count ? r('socialNote', { count: now.social[key].people, share: Math.round(now.social[key].top_share * 100) }) : undefined} />)}
    </Section>

    <Section title={t('forYou.title')}>
      <Figure label={r('visits')} now={now.for_you.visits} before={before.for_you.visits} />
      <Figure label={r('watched')} now={now.for_you.watched_per_visit} note={r('median')} />
      <Figure label={r('hidden')} now={now.for_you.hides} before={before.for_you.hides} />
    </Section>

    <section className="admin-block">
      <h3>{r('emails')}</h3>
      {Object.keys(now.emails.by_kind).length === 0
        ? <p className="ws-empty">{r('noEmails')}</p>
        : <dl className="admin-facts">
          {Object.entries(now.emails.by_kind).sort().map(([kind, counts]) => <div key={kind}>
            <dt>{EMAILS.includes(kind) ? r(`email.${kind}`) : kind}</dt>
            <dd>{r('sent', { count: counts.sent })}{counts.failed ? <span className="is-warn"> · {r('failed', { count: counts.failed })}</span> : null}</dd>
          </div>)}
        </dl>}
      {now.emails.returned_48h !== null && <p className="ws-lede">{r('returned', { share: Math.round(now.emails.returned_48h * 100) })}</p>}
    </section>
  </div>
}
