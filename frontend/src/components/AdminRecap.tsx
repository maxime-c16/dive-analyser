import { useEffect, useState } from 'react'
import { AlertTriangle, ChevronLeft, ChevronRight } from 'lucide-react'
import { getMonthlyRecap, type MonthlyRecap } from '../services/adminRecapApi'
import PageLoading from './PageLoading'

const FIRSTS: Record<string, string> = {
  first_perfect: 'First perfect', first_height: 'New height', first_success: 'First landed', first_dive: 'First recorded',
}
const EMAILS: Record<string, string> = {
  club: 'Club follow-ups', session: 'Session online', batch: 'Dives deposited', invite: 'Invites', calendar: 'Calendar',
}

export function shiftMonth(month: string, by: number): string {
  const [year, number] = month.split('-').map(Number)
  const at = new Date(Date.UTC(year, number - 1 + by, 1))
  return `${at.getUTCFullYear()}-${String(at.getUTCMonth() + 1).padStart(2, '0')}`
}

function monthName(month: string) {
  const [year, number] = month.split('-').map(Number)
  return new Date(Date.UTC(year, number - 1, 1)).toLocaleDateString(undefined, { month: 'long', year: 'numeric', timeZone: 'UTC' })
}

function Change({ now, before }: { now: number; before: number }) {
  const delta = now - before
  if (!delta) return <span className="text-app-muted">=</span>
  return <span className={delta > 0 ? 'text-emerald-400' : 'text-amber-400'}>{delta > 0 ? '+' : ''}{delta}</span>
}

function Figure({ label, now, before, note }: { label: string; now: number; before?: number; note?: string }) {
  return <div className="border border-app bg-app-panel p-4">
    <p className="text-xs uppercase tracking-wide text-app-muted">{label}</p>
    <p className="mt-1 text-2xl font-semibold text-app-text">
      {now}{before !== undefined && <span className="ml-2 text-sm font-medium"><Change now={now} before={before} /></span>}
    </p>
    {note && <p className="mt-1 text-xs text-app-muted">{note}</p>}
  </div>
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return <section className="space-y-3">
    <h3 className="text-lg font-semibold text-app-text">{title}</h3>
    <div className="grid grid-cols-2 gap-3 md:grid-cols-4">{children}</div>
  </section>
}

/** Administration > Recap: the monthly recap email's figures, month by month. */
export default function AdminRecap({ month, onMonth }: { month: string | null; onMonth: (month: string) => void }) {
  const [data, setData] = useState<MonthlyRecap | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let live = true
    setData(null)
    setError(null)
    getMonthlyRecap(month ?? undefined)
      .then(recap => { if (live) setData(recap) })
      .catch(() => { if (live) setError('The recap could not be loaded.') })
    return () => { live = false }
  }, [month])

  if (error) return <div role="alert" className="flex gap-3 border border-amber-700/60 bg-amber-950/20 p-4 text-sm text-amber-100"><AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />{error}</div>
  if (!data) return <PageLoading message="Loading…" />
  const { current: now, previous: before } = data
  const shown = now.month.slice(0, 7)
  const thisMonth = new Date().toISOString().slice(0, 7)  // not over yet: the recap stops at last month
  const weekly = now.members.weekly_active
  const top = Math.max(1, ...weekly)
  const social = (['reactions', 'likes', 'comments', 'messages'] as const)
  const socialLabel = { reactions: 'Reactions', likes: 'Likes', comments: 'Comments', messages: 'Messages' }

  return <div className="space-y-8">
    <div className="flex flex-wrap items-center gap-2">
      <button type="button" aria-label="Previous month" onClick={() => onMonth(shiftMonth(shown, -1))} className="touch-target inline-flex items-center justify-center border border-app px-3 text-app-text"><ChevronLeft className="h-4 w-4" /></button>
      <h2 className="min-w-[12rem] text-center text-xl font-semibold capitalize text-app-text">{monthName(shown)}</h2>
      <button type="button" aria-label="Next month" disabled={shiftMonth(shown, 1) >= thisMonth} onClick={() => onMonth(shiftMonth(shown, 1))} className="touch-target inline-flex items-center justify-center border border-app px-3 text-app-text disabled:opacity-40"><ChevronRight className="h-4 w-4" /></button>
      <span className="basis-full text-sm text-app-muted sm:ml-2 sm:basis-auto">compared with {monthName(before.month.slice(0, 7))}</span>
    </div>

    <Section title="Members">
      <Figure label="Accounts" now={now.members.accounts} before={before.members.accounts} />
      <Figure label="New accounts" now={now.members.new} before={before.members.new} />
      <Figure label="Came at least once" now={now.members.active} before={before.members.active} />
      <div className="border border-app bg-app-panel p-4">
        <p className="text-xs uppercase tracking-wide text-app-muted">Active per week</p>
        <div className="mt-2 flex h-16 items-end gap-2" aria-label={`Active members per week: ${weekly.join(', ')}`}>
          {weekly.map((value, index) => <div key={index} className="flex flex-1 flex-col items-center gap-1">
            <span className="text-xs text-app-text">{value}</span>
            <div className="w-full rounded-sm bg-[var(--app-accent)]" style={{ height: `${Math.max(4, (value / top) * 40)}px` }} />
          </div>)}
        </div>
      </div>
    </Section>
    {now.members.dormant.length > 0 && <p className="text-sm text-app-muted">Not seen for 30 days ({now.members.dormant.length}): {now.members.dormant.join(', ')}</p>}

    <Section title="Dives">
      <Figure label="Clips added" now={now.content.clips} before={before.content.clips} />
      <Figure label="Clips triaged" now={now.content.triaged} before={before.content.triaged} />
      <Figure label="Synchro reviewed" now={now.content.synchro_reviewed} before={before.content.synchro_reviewed} />
      <Figure label="Firsts" now={now.content.moments} before={before.content.moments}
        note={Object.entries(now.content.moment_kinds).sort((a, b) => b[1] - a[1]).map(([kind, count]) => `${FIRSTS[kind] ?? kind} ${count}`).join(' · ')} />
    </Section>

    <Section title="Club life">
      {social.map(key => <Figure key={key} label={socialLabel[key]} now={now.social[key].count} before={before.social[key].count}
        note={now.social[key].count ? `${now.social[key].people} ${now.social[key].people === 1 ? 'person' : 'people'} · most active ${Math.round(now.social[key].top_share * 100)} %` : undefined} />)}
    </Section>

    <Section title="For You">
      <Figure label="Visits" now={now.for_you.visits} before={before.for_you.visits} />
      <Figure label="Clips watched per visit" now={now.for_you.watched_per_visit} note="median" />
      <Figure label="Clips hidden" now={now.for_you.hides} before={before.for_you.hides} />
    </Section>

    <section className="space-y-3">
      <h3 className="text-lg font-semibold text-app-text">Emails to members</h3>
      {Object.keys(now.emails.by_kind).length === 0
        ? <p className="text-sm text-app-muted">No email sent this month.</p>
        : <ul className="divide-y divide-[var(--app-border)] border border-app bg-app-panel">
          {Object.entries(now.emails.by_kind).sort().map(([kind, counts]) => <li key={kind} className="flex justify-between p-3 text-sm text-app-text">
            <span>{EMAILS[kind] ?? kind}</span>
            <span>{counts.sent} sent{counts.failed ? <span className="text-amber-400"> · {counts.failed} failed</span> : null}</span>
          </li>)}
        </ul>}
      {now.emails.returned_48h !== null && <p className="text-sm text-app-muted">Came back within 48 h: {Math.round(now.emails.returned_48h * 100)} %</p>}
    </section>
  </div>
}
