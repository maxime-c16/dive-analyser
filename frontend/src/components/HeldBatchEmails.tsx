import { useCallback, useEffect, useState } from 'react'
import { Loader2, Mail, Send, X } from 'lucide-react'
import {
  discardHeldEmails,
  listHeldEmails,
  releaseHeldEmails,
  type HeldEmailGroup,
} from '../services/depositsApi'

function stamp(value?: string | null) {
  return value ? new Date(`${value}Z`).toLocaleString() : '—'
}

/**
 * Administration > Emails. Auto-ingested clips park a "pick up your dives"
 * email here: nothing reaches a friend until an admin confirms. Each session
 * queues its own row, but the sender mails each diver once for all their
 * sessions, so the list shows one card per diver and recipient.
 * Release schedules the email (the cron sends within ~15 minutes); Skip
 * drops it for good. Friends can still opt out in their profile.
 */
export default function HeldBatchEmails() {
  const [groups, setGroups] = useState<HeldEmailGroup[] | null>(null)
  const [total, setTotal] = useState(0)
  const [nextOffset, setNextOffset] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const page = await listHeldEmails()
      setGroups(page.groups)
      setTotal(page.total)
      setNextOffset(page.nextOffset)
      setError(null)
    } catch {
      setError('Unable to load the held emails.')
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  async function loadMore() {
    if (nextOffset === null) return
    setBusy(true)
    try {
      const page = await listHeldEmails(nextOffset)
      setGroups((current) => [...(current ?? []), ...page.groups])
      setTotal(page.total)
      setNextOffset(page.nextOffset)
    } catch {
      setError('Unable to load the held emails.')
    } finally {
      setBusy(false)
    }
  }

  async function act(kind: 'release' | 'discard', target?: HeldEmailGroup) {
    if (!groups) return
    setBusy(true)
    setNotice(null)
    try {
      const targets = target ? [target] : undefined
      await (kind === 'release' ? releaseHeldEmails(targets) : discardHeldEmails(targets))
      const count = target ? 1 : total
      setNotice(
        kind === 'release'
          ? `${count} email(s) confirmed — they go out within about 15 minutes.`
          : `${count} email(s) skipped.`,
      )
      await load()
    } catch {
      setError('The action failed. Nothing was sent.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <section aria-label="Held batch emails" className="space-y-4">
      <div className="sm:flex sm:items-end sm:justify-between">
        <div>
          <h2 className="text-xl font-semibold text-app-text">Emails awaiting confirmation</h2>
          <p className="mt-1 max-w-2xl text-sm text-app-muted">
            Each diver gets a single email covering all their sessions. Nothing is sent until you confirm.
          </p>
        </div>
        {groups && groups.length > 0 && (
          <div className="mt-4 flex gap-2 sm:mt-0">
            <button
              type="button"
              disabled={busy}
              onClick={() => void act('release')}
              className="touch-target inline-flex items-center gap-2 bg-app-accent px-4 text-sm font-semibold text-white disabled:opacity-50"
            >
              <Send className="h-4 w-4" aria-hidden /> Send all ({total})
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => void act('discard')}
              className="touch-target inline-flex items-center gap-2 border border-app px-4 text-sm text-app-muted hover:text-app-text disabled:opacity-50"
            >
              <X className="h-4 w-4" aria-hidden /> Skip all
            </button>
          </div>
        )}
      </div>

      {error && <div role="alert" className="border border-amber-700/60 bg-amber-950/20 p-4 text-sm text-amber-100">{error}</div>}
      {notice && <div role="status" className="border border-app bg-app-panel p-3 text-sm text-app-text">{notice}</div>}
      {groups === null && !error && (
        <div className="flex items-center gap-2 p-6 text-sm text-app-muted"><Loader2 className="h-4 w-4 animate-spin" aria-hidden /> Loading…</div>
      )}
      {groups && groups.length === 0 && (
        <div className="border border-app bg-app-panel p-8 text-center text-sm text-app-muted">No email is waiting for confirmation.</div>
      )}
      {groups && groups.length > 0 && (
        <ul className="divide-y divide-[var(--app-border)] border border-app bg-app-panel">
          {groups.map((group) => (
            <li key={`${group.diver_id}:${group.user_id}`} className="flex flex-wrap items-center justify-between gap-3 p-4">
              <div className="flex min-w-0 items-center gap-3">
                <Mail className="h-5 w-5 shrink-0 text-app-accent" aria-hidden />
                <div className="min-w-0">
                  <div className="font-medium text-app-text">
                    {group.diver_name ?? 'Unknown diver'} · {group.clips} clip{group.clips === 1 ? '' : 's'}
                    {group.sessions > 1 && <span className="text-app-muted"> · {group.sessions} sessions</span>}
                  </div>
                  <div className="truncate text-xs text-app-muted">
                    To {group.recipient_name ?? '—'} ({group.recipient_email ?? '—'}) · queued {stamp(group.queued_at)}
                  </div>
                </div>
              </div>
              <div className="flex gap-2">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void act('release', group)}
                  className="touch-target inline-flex items-center gap-2 border border-app-strong bg-app-panel px-3 text-sm font-medium text-app-text disabled:opacity-50"
                >
                  <Send className="h-4 w-4" aria-hidden /> Send
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void act('discard', group)}
                  className="touch-target inline-flex items-center gap-2 border border-app px-3 text-sm text-app-muted hover:text-app-text disabled:opacity-50"
                >
                  Skip
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
      {nextOffset !== null && (
        <button
          type="button"
          disabled={busy}
          onClick={() => void loadMore()}
          className="touch-target w-full border border-app px-4 text-sm text-app-muted hover:text-app-text disabled:opacity-50"
        >
          Show more ({total - (groups?.length ?? 0)} left)
        </button>
      )}
    </section>
  )
}
