import type { AuthUser } from '../contexts/AuthContext'
import { runSessionMutation } from '../contexts/sessionMutex'

/**
 * Deposit-batch review client ("Récupérer mes plongeons").
 *
 * Same-origin fetch with session cookies. The backend owns batch state;
 * this module only transports it. Claim links are public (magic token),
 * everything else requires a live session.
 */

/** Ownership, rather than admin/depositor access, determines who can accept. */
export function canAcceptDeposits(user: AuthUser | null, diverId: number | null): boolean {
  return diverId !== null && !!user?.divers.some(
    (diver) => diver.diver_id === diverId && diver.access_kind === 'OWNER',
  )
}

export type PendingBatch = {
  batch_id: string
  diver_id: number | null
  diver_name: string | null
  total: number
  pending: number
  first_created: string | null
}

export type ReviewDive = {
  id: number
  batch_id: string | null
  diver_id: number | null
  dive_code: string
  height: string
  performance: string
  phase1_performance: string | null
  phase2_performance: string | null
  dive_datetime: string | null
  video_uuid: string | null
  notes: string | null
  visibility: string
  accepted_at: string | null
  pending_acceptance: boolean
  deposited_by: string | null
  evaluator_note: string | null
}

export type BatchDetail = {
  batch_id: string
  diver_id: number | null
  diver_name: string | null
  dives: ReviewDive[]
}

export class DepositApiError extends Error {
  constructor(public readonly status: number) {
    super(`HTTP ${status}`)
  }
}

async function readJson(response: Response): Promise<unknown> {
  if (!response.ok) throw new DepositApiError(response.status)
  return response.json()
}

export async function listPendingBatches(): Promise<PendingBatch[]> {
  const data = (await readJson(
    await fetch('/api/v1/deposits/pending', {
      credentials: 'same-origin',
      cache: 'no-store',
    }),
  )) as { batches?: unknown }
  return Array.isArray(data.batches) ? (data.batches as PendingBatch[]) : []
}

function diverQuery(diverId?: number | null): string {
  return diverId == null ? '' : `?diver_id=${encodeURIComponent(String(diverId))}`
}

/** In-app review route. A batch can span divers, so the link names the diver. */
export function batchReviewPath(batchId: string, diverId?: number | null): string {
  const base = `/deposits/${encodeURIComponent(batchId)}`
  return diverId == null ? base : `${base}?diver=${encodeURIComponent(String(diverId))}`
}

export async function getBatch(batchId: string, diverId?: number | null): Promise<BatchDetail> {
  const data = (await readJson(
    await fetch(`/api/v1/deposits/batches/${encodeURIComponent(batchId)}${diverQuery(diverId)}`, {
      credentials: 'same-origin',
      cache: 'no-store',
    }),
  )) as BatchDetail
  return data
}

export async function acceptBatch(
  batchId: string,
  diveIds?: number[],
  diverId?: number | null,
): Promise<{ batch_id: string; accepted: number[] }> {
  const data = (await readJson(
    await fetch(`/api/v1/deposits/batches/${encodeURIComponent(batchId)}/accept${diverQuery(diverId)}`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(diveIds && diveIds.length > 0 ? { dive_ids: diveIds } : {}),
    }),
  )) as { batch_id: string; accepted: number[] }
  return data
}

export async function editPendingDive(
  diveId: number,
  patch: { dive_code?: string; height?: string; notes?: string | null },
): Promise<ReviewDive> {
  const data = (await readJson(
    await fetch(`/api/v1/deposits/dives/${diveId}`, {
      method: 'PATCH',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    }),
  )) as ReviewDive
  return data
}

export function claimTokenFromHash(hash: string): string {
  const match = /#t=([^&]+)/.exec(hash || '')
  return match ? decodeURIComponent(match[1]) : ''
}

export async function peekClaim(
  token: string,
): Promise<{ valid: boolean; batch_id: string; diver_id: number | null; diver_name: string | null; pending: number }> {
  const data = (await readJson(
    await fetch('/api/v1/deposits/claim/peek', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token }),
    }),
  )) as { valid: boolean; batch_id: string; diver_id: number | null; diver_name: string | null; pending: number }
  return data
}

/** `claimed_at` stamps every clip this link accepted: it pages their downloads. */
export type RedeemedClaim = { batch_id: string; diver_id: number | null; accepted: number; claimed_at: string | null
  /** The link had already been used, by this signed-in member: nothing new was accepted. */
  reopened?: boolean }

/** Signs the recipient in and accepts the clips the link covers (the link is the claim). */
export async function redeemClaim(token: string): Promise<RedeemedClaim> {
  // Like login, redeeming signs the recipient in: serialize with logout so
  // the fresh cookie survives whichever response the browser applies last.
  const data = (await readJson(
    await runSessionMutation(() => fetch('/api/v1/deposits/claim/redeem', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token }),
    })),
  )) as Partial<RedeemedClaim>
  return {
    batch_id: data.batch_id ?? '',
    diver_id: data.diver_id ?? null,
    accepted: typeof data.accepted === 'number' ? data.accepted : 0,
    claimed_at: data.claimed_at ?? null,
    ...(data.reopened ? { reopened: true } : {}),
  }
}

export async function getBatchEmailPref(): Promise<boolean> {
  const data = await readJson(await fetch('/api/v1/deposits/email-pref', {
    credentials: 'same-origin',
    cache: 'no-store',
  })) as { enabled?: unknown }
  if (typeof data.enabled !== 'boolean') throw new Error('Missing email preference')
  return data.enabled
}

export async function setBatchEmailPref(enabled: boolean): Promise<boolean> {
  const data = (await readJson(
    await fetch('/api/v1/deposits/email-pref', {
      method: 'PUT',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled }),
    }),
  )) as { enabled?: unknown }
  if (typeof data.enabled !== 'boolean') throw new Error('Missing email preference')
  return data.enabled
}

/** Every held session of one diver for one recipient: they go out as one email. */
export type HeldEmailGroup = {
  diver_id: number
  diver_name: string | null
  user_id: number
  recipient_name: string | null
  recipient_email: string | null
  sessions: number
  clips: number
  queued_at: string | null
}

/** A confirmed email that waits for a later time (`send_at`, UTC without zone). */
export type ScheduledEmailGroup = Omit<HeldEmailGroup, 'queued_at'> & { send_at: string | null }

/** A diver filmed in a session whose email has not gone out, who has no account: no email can reach them. */
export type DiverWithoutAccount = { diver_id: number; diver_name: string | null; clips: number; invited: boolean }

export type HeldEmailPage = {
  groups: HeldEmailGroup[]
  total: number
  nextOffset: number | null
  /** First page only; `scheduledTotal` counts them all (listScheduledEmails pages the rest). */
  scheduled: ScheduledEmailGroup[]
  scheduledTotal: number
  /** First page only; `noAccountTotal` counts them all (listDiversWithoutAccount pages the rest). */
  noAccount: DiverWithoutAccount[]
  noAccountTotal: number
}

export type SidePage<T> = { items: T[]; total: number; nextOffset: number | null }

async function sidePage<T>(path: string, offset: number): Promise<SidePage<T>> {
  const data = (await readJson(
    await fetch(`/api/v1/deposits/outbox/${path}?offset=${offset}`, { credentials: 'same-origin', cache: 'no-store' }),
  )) as { items?: unknown; total?: unknown; next_offset?: unknown }
  const items = Array.isArray(data.items) ? (data.items as T[]) : []
  return {
    items,
    total: typeof data.total === 'number' ? data.total : items.length,
    nextOffset: typeof data.next_offset === 'number' ? data.next_offset : null,
  }
}

export const listScheduledEmails = (offset: number) => sidePage<ScheduledEmailGroup>('scheduled', offset)
export const listDiversWithoutAccount = (offset: number) => sidePage<DiverWithoutAccount>('no-account', offset)

/** Admin: batch emails parked until someone confirms them, one entry per diver + recipient (paged). */
export async function listHeldEmails(offset = 0): Promise<HeldEmailPage> {
  const data = (await readJson(
    await fetch(`/api/v1/deposits/outbox/held?offset=${offset}`, { credentials: 'same-origin', cache: 'no-store' }),
  )) as { groups?: unknown; total?: unknown; next_offset?: unknown; scheduled?: unknown; scheduled_total?: unknown; no_account?: unknown; no_account_total?: unknown }
  const groups = Array.isArray(data.groups) ? (data.groups as HeldEmailGroup[]) : []
  const scheduled = Array.isArray(data.scheduled) ? (data.scheduled as ScheduledEmailGroup[]) : []
  const noAccount = Array.isArray(data.no_account) ? (data.no_account as DiverWithoutAccount[]) : []
  return {
    groups,
    total: typeof data.total === 'number' ? data.total : groups.length,
    nextOffset: typeof data.next_offset === 'number' ? data.next_offset : null,
    scheduled,
    scheduledTotal: typeof data.scheduled_total === 'number' ? data.scheduled_total : scheduled.length,
    noAccount,
    noAccountTotal: typeof data.no_account_total === 'number' ? data.no_account_total : noAccount.length,
  }
}

type GroupKey = Pick<HeldEmailGroup, 'diver_id' | 'user_id'>

async function outboxAction(action: 'release' | 'discard' | 'unschedule', groups?: GroupKey[], extra: Record<string, unknown> = {}): Promise<number> {
  const data = (await readJson(
    await fetch(`/api/v1/deposits/outbox/${action}`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ...(groups ? { groups: groups.map(({ diver_id, user_id }) => ({ diver_id, user_id })) } : {}),
        ...extra,
      }),
    }),
  )) as { released?: number; discarded?: number; held?: number }
  return data.released ?? data.discarded ?? data.held ?? 0
}

/** No groups = every held email; a group covers all its held sessions. `sendAt` = not before then (default now). */
export const releaseHeldEmails = (groups?: GroupKey[], sendAt?: Date) =>
  outboxAction('release', groups, sendAt ? { send_at: sendAt.toISOString() } : {})
export const discardHeldEmails = (groups?: GroupKey[]) => outboxAction('discard', groups)
/** Scheduled emails go back to waiting for a go-ahead. */
export const unscheduleEmails = (groups: GroupKey[]) => outboxAction('unschedule', groups)

/** What a reaction link of a session email carries: `/react#t=…&d=<dive>&k=<kind>`. */
export type EmailLink =
  | { token: string; diveId: number; kind: string }
  | { token: string; occurrenceId: number; state: 'interested' | 'declined' }

/** What an email pill asks for: a reaction or vote on a plongeon, or an answer for a session. */
export function reactionLinkFromHash(hash: string): EmailLink | null {
  const params = new URLSearchParams((hash || '').replace(/^#/, ''))
  const token = params.get('t') || '', kind = params.get('k') || ''
  const diveId = Number(params.get('d')), occurrenceId = Number(params.get('o'))
  if (!token || !kind) return null
  if (params.has('o')) {
    return Number.isInteger(occurrenceId) && occurrenceId > 0 && (kind === 'interested' || kind === 'declined')
      ? { token, occurrenceId, state: kind } : null
  }
  return Number.isInteger(diveId) && diveId > 0 ? { token, diveId, kind } : null
}

export type EmailReaction = { kind: string; label: string; dive_code: string; diver_name: string | null }
export type EmailAnswer = { state: 'interested' | 'declined'; title: string; starts_at: string | null }

/** Records "I'll be there" / "not this time" for a session. It never signs anyone in. */
export async function answerFromEmail(link: { token: string; occurrenceId: number; state: string }): Promise<EmailAnswer> {
  return (await readJson(
    await fetch('/api/v1/email-actions/interest', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: link.token, occurrence_id: link.occurrenceId, state: link.state }),
    }),
  )) as EmailAnswer
}

/** Records the email recipient's reaction. It never signs anyone in. */
export async function reactFromEmail(link: { token: string; diveId: number; kind: string }): Promise<EmailReaction> {
  return (await readJson(
    await fetch('/api/v1/email-actions/reaction', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: link.token, dive_id: link.diveId, kind: link.kind }),
    }),
  )) as EmailReaction
}
