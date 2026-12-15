import { clearRouteReads } from '../services/routeRead'
// Calendar API client (server authority: backend/app/api/v1/calendar.py).
// Every response is account-scoped and served with Cache-Control: no-store;
// nothing here is cached across accounts.

export type Kind = 'club' | 'group' | 'personal' | 'federal'
export type Audience = 'group' | 'club' | 'community' | 'invited'
export type EventType = 'training' | 'camp' | 'outing' | 'competition' | 'other'
export type Interest = 'interested' | 'maybe' | 'declined'
export type Role = 'member' | 'coach' | 'manager'

export interface EventSummary {
  id: number; calendar_id: number; calendar_kind: Kind; club_id: number | null; event_type: EventType
  audience: Audience; status: 'draft' | 'published' | 'cancelled'; title: string; timezone: string; version: number
  calendar_name: string | null; training_group_id: number | null
}
export type SessionMedia = { standalone?: boolean; session_id: number; date: string; clips: number; recordings: number }
export interface Occurrence {
  shared_session_id?: number | null
  id: number; occurrence_key: string; status: 'scheduled' | 'cancelled'; is_all_day: boolean
  starts_at: string | null; ends_at: string | null; start_date: string | null; end_date: string | null
  venue_name: string | null; version: number; event: EventSummary; my_interest: Interest | null
  my_absence_reported: boolean; local_date: string; local_start: string | null; local_end: string | null
  imported: boolean; local_end_date: string; series_date: string | null; detached: boolean
  open_access?: boolean
}
export interface Recurrence {
  weekdays: number[]; start_time: string; end_time: string; first_date: string; until_date: string
  pattern_from: string; excluded_dates: string[]
}
export interface ItineraryItem {
  local_date: string; start_time: string | null; end_time: string | null; venue_name: string | null; label: string | null
}
export type Scope = 'one' | 'future' | 'all'
export interface ScheduleEdit {
  expected_version: number; scope: Scope; occurrence_id?: number; when?: When; cancel?: boolean
  weekdays?: number[]; start_time?: string; end_time?: string; until_date?: string; excluded_dates?: string[]
  venue_name?: string | null
}
export interface Responses { interested: number; maybe: number; declined: number; absences: number; dive_links: number }
interface Slot { date: string; start: string | null; end: string | null }
export interface SchedulePlan {
  scope: Scope; pivot: string | null; unchanged: number
  moved: { occurrence_id: number; from: Slot; to: Slot; responses: Responses }[]
  cancelled: (Slot & { occurrence_id: number; responses: Responses })[]
  created: (Slot & { series_date: string })[]
  kept: (Slot & { occurrence_id: number; reason: 'cancelled' | 'edited_individually' })[]
}
export interface SchedulePreview {
  plan: SchedulePlan; plan_hash: string; event_version?: number | null
  summary: { created: number; moved: number; cancelled: number; unchanged: number; kept: number
    responses_kept: number; responses_on_cancelled: number; absences_affected: number }
}
export interface Resource {
  id: number; kind: string; label: string; url: string | null; deadline_kind: string | null; due_at: string | null
  edition_label: string | null; source_verified_at: string | null
  opens_at?: string | null; my_completed?: boolean
}
export interface Change { kind: 'time_changed' | 'venue_changed' | 'cancelled'; at: string; fields: string[] }
export interface OccurrenceDetail extends Occurrence {
  resources: Resource[]; description: string; venue_address: string | null; map_url: string | null
  can_edit: boolean; can_report_absence: boolean; following: boolean; my_invitation: string | null
  organizer_name: string | null; changes: Change[]; going?: Going
}
export interface Attendee { user_id: number; display_name: string; avatar_url: string | null; avatar_hud: 'orbit' | 'reticle' | 'depth' }
export interface Going { interested: number; maybe: number; people: Attendee[] }
export interface EventDetail extends EventSummary {
  description: string; venue_name: string | null; venue_address: string | null; map_url: string | null
  organizer_user_id: number | null; organizer_name: string | null; my_invitation: string | null
  resources: Resource[]; occurrences: Occurrence[]; following: boolean; can_edit: boolean; changes: Change[]
  recurrence: Recurrence | null; itinerary: ItineraryItem[]; imported: boolean
}
export interface CalendarInfo {
  id: number; kind: Kind; name: string; club_id: number | null; training_group_id: number | null
  following: boolean; can_publish: boolean; allowed_audiences: Audience[]
}
export interface Group { id: number; club_id: number; slug: string; name: string }
export interface MyClub {
  club: { id: number; slug: string; name: string; short_name: string | null; timezone: string }
  membership: { id: number; role: Role; can_publish: boolean; can_assign_groups: boolean; source: string }
  group: Group | null; self_declared: boolean
}
export interface RosterEntry {
  user_id: number; display_name: string; role: Role; group_id: number | null; membership_id: number | null
  can_publish: boolean | null; can_assign_groups: boolean | null; self_declared: boolean | null
  group_since: string | null
}
export interface Roster {
  club_id: number; my_role: Role | null; can_assign_groups: boolean; can_manage_members: boolean
  groups: Group[]; items: RosterEntry[]
}
export interface TrainingOpening {
  id: number; club_id: number; eligible_group_id: number; eligible_group_name: string
  competition_event_id: number | null; competition_title: string | null; label: string | null
  starts_on: string; ends_on: string
}
export interface ClubTrainingOpenings { club_id: number; can_manage: boolean; items: TrainingOpening[] }
export interface EventClubOpeningScope {
  club_id: number; club_name: string; groups: Group[]; openings: TrainingOpening[]
}
export interface EventTrainingOpenings {
  event_id: number; default_starts_on: string | null; default_ends_on: string | null
  clubs: EventClubOpeningScope[]; next_cursor?: number | null
}
export interface Invitation { user_id: number; display_name: string; status: string; responded_at: string | null }
export interface LinkableDive {
  id: number; dive_code: string; dive_datetime: string; linked: boolean; height?: string | null
  performance?: string | null; phase1_performance?: string | null; phase2_performance?: string | null; poster_url?: string | null
}
export interface When {
  all_day: boolean; start_local?: string; end_local?: string; start_date?: string; end_date?: string
}
export interface EventInput {
  calendar_id: number | null; event_type: EventType; audience: Audience; status: 'draft' | 'published'
  title: string; description: string; venue_name: string | null; venue_address: string | null
  map_url: string | null; timezone: string; when: When
  recurrence?: { weekdays: number[]; until_date: string; excluded_dates: string[] }
  itinerary?: ItineraryItem[]; registration_url?: string | null
}

// Official meet results (backend/app/api/v1/meet_results.py). Numbers are the
// published sheet's, never recomputed here (docs/SCORING.md §4).
export interface MeetDive {
  dive_code: string; height: number; dd: number; judges: number[]; cumul: number; points: number
  running_total: number; penalty: number | null
}
export interface MeetEntry {
  id: number; rank: number | null; diver_name: string; birth_year: number | null; club_name: string; total: number | null
  status: 'disqualified' | 'withdrawn' | 'knocked_out' | null; guest: boolean; dives: MeetDive[]
  /** The viewer's own row (automatic, unambiguous account match). */
  is_me: boolean
  /** Linked account, shown to the account itself and its club mates only. */
  account: MeetAccount | null
  /** Administrators only (null otherwise): where the link comes from, and whether the row can be linked. */
  link_source: 'auto' | 'admin' | null
  linkable: boolean | null
  /** Administrators only: the linked account exists but is deactivated. */
  account_inactive?: boolean | null
}
export interface MeetAccount { user_id: number; display_name: string; avatar_url: string | null; avatar_hud: 'orbit' | 'reticle' | 'depth' }
export interface MeetAccountCandidate extends MeetAccount { diver_names: string[] }
export interface MeetEvent { id: number; title: string; board: string; entries: MeetEntry[] }
export interface MeetResults { source_name: string; meet_date: string | null; imported_at: string; events: MeetEvent[] }
export interface MeetResultsPage { can_import: boolean; available: boolean; results: MeetResults | null; can_manage_links?: boolean }
/** Parser warning; `kind` is stable and translated by the client. */
export interface MeetWarning {
  kind: 'dive_ignored' | 'line_ignored' | 'points_mismatch' | 'total_mismatch' | 'place_beyond_entries'
  line?: number; diver?: string; event?: string; dive?: number; printed?: string; expected?: string
}
export interface MeetPreview {
  meet_date: string | null; date_matches: boolean | null; events: { title: string; board: string; entries: number }[]
  entry_count: number; dive_count: number; warnings: MeetWarning[]; warnings_truncated: boolean; replaces: boolean
  linked_count: number
}

export class CalendarError extends Error {
  constructor(public status: number, public code: string, message: string) { super(message) }
}

const BASE = '/api/v1/calendar'

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const write = init.method && init.method !== 'GET'
  if (write) clearRouteReads('calendar:')
  const response = await fetch(BASE + path, {
    credentials: 'same-origin', cache: 'no-store', ...init,
    headers: { ...(typeof init.body === 'string' ? { 'Content-Type': 'application/json' } : {}), ...(init.headers || {}) },
  })
  if (write || response.status === 401 || response.status === 403) clearRouteReads('calendar:')
  if (response.status === 204) return undefined as T
  const data = await response.json().catch(() => null)
  if (!response.ok) {
    const detail = data?.detail
    const code = typeof detail === 'object' && detail?.code ? detail.code : `http_${response.status}`
    const message = typeof detail === 'object' && detail?.message ? detail.message : typeof detail === 'string' ? detail : ''
    throw new CalendarError(response.status, code, message)
  }
  return data as T
}
const json = (method: string, body?: unknown): RequestInit => ({ method, body: body === undefined ? undefined : JSON.stringify(body) })
const pdf = (method: string, file: Blob): RequestInit => ({ method, body: file, headers: { 'Content-Type': 'application/pdf' } })

export const calendarApi = {
  async media(start: string, end: string, signal?: AbortSignal, sessionId?: number): Promise<{ items: SessionMedia[] }> {
    // Follow keyset cursors; a window past the page cap fails instead of showing partial counts.
    const items: SessionMedia[] = []
    let cursor: number | null = null
    for (let page = 0; page < 10; page++) {
      const q = new URLSearchParams(sessionId ? { session_id: String(sessionId) } : { start, end })
      q.set('limit', '200')
      if (cursor !== null) q.set('cursor', String(cursor))
      const data: { items: SessionMedia[]; next_cursor: number | null } = await request(`/media?${q}`, { signal })
      items.push(...data.items)
      cursor = data.next_cursor
      if (cursor === null) return { items }
    }
    throw new CalendarError(0, 'incomplete_media', 'Calendar media exceeds its page limit; no partial counts are returned.')
  },
  me: () => request<{ clubs: MyClub[] }>('/me'),
  calendars: () => request<{ items: CalendarInfo[] }>('/calendars'),
  async occurrences(from: string, to: string, signal?: AbortSignal): Promise<Occurrence[]> {
    // Follow keyset cursors so a busy month is never silently truncated.
    const items: Occurrence[] = []
    let cursor: string | null = null
    for (let page = 0; page < 10; page++) {
      const q = new URLSearchParams({ from, to, limit: '200' })
      if (cursor) q.set('cursor', cursor)
      const data: { items: Occurrence[]; next_cursor: string | null } = await request(`/occurrences?${q}`, { signal })
      items.push(...data.items)
      cursor = data.next_cursor
      if (!cursor) break
    }
    if (cursor) throw new CalendarError(0, 'incomplete_occurrences', 'The calendar exceeds its page limit; no partial agenda is returned.')
    return items
  },
  occurrence: (id: number) => request<OccurrenceDetail>(`/occurrences/${id}`),
  event: (id: number) => request<EventDetail>(`/events/${id}`),
  createEvent: (input: EventInput, idempotencyKey: string) =>
    request<EventDetail>('/events', { ...json('POST', input), headers: { 'Idempotency-Key': idempotencyKey } }),
  updateEvent: (id: number, body: Partial<EventInput> & { expected_version: number; status?: 'published' }) =>
    request<EventDetail>(`/events/${id}`, json('PATCH', body)),
  setStepCompleted: (eventId: number, resourceId: number, completed: boolean) =>
    request<Resource>(`/events/${eventId}/resources/${resourceId}/completion`, json('PUT', { completed })),
  cancelEvent: (id: number, expected_version: number) => request<EventDetail>(`/events/${id}/cancel`, json('POST', { expected_version })),
  updateOccurrence: (id: number, body: { expected_version: number; when?: When; venue_name?: string | null }) =>
    request<OccurrenceDetail>(`/occurrences/${id}`, json('PATCH', body)),
  cancelOccurrence: (id: number, expected_version: number) =>
    request<OccurrenceDetail>(`/occurrences/${id}/cancel`, json('POST', { expected_version })),
  previewSchedule: (eventId: number, body: ScheduleEdit) =>
    request<SchedulePreview>(`/events/${eventId}/schedule/preview`, json('POST', body)),
  applySchedule: (eventId: number, body: ScheduleEdit & { plan_hash: string }) =>
    request<SchedulePreview>(`/events/${eventId}/schedule/apply`, json('POST', body)),
  setInterest: (id: number, state: Interest | null) => request<OccurrenceDetail>(`/occurrences/${id}/interest`, json('PUT', { state })),
  setAbsence: (id: number, absent: boolean) => request<OccurrenceDetail>(`/occurrences/${id}/absence`, json('PUT', { absent })),
  followEvent: (id: number, on: boolean) => request<void>(`/events/${id}/follow`, { method: on ? 'PUT' : 'DELETE' }),
  followCalendar: (id: number, on: boolean) => request<void>(`/calendars/${id}/follow`, { method: on ? 'PUT' : 'DELETE' }),
  invitations: (eventId: number) => request<{ items: Invitation[] }>(`/events/${eventId}/invitations`),
  invite: (eventId: number, user_ids: number[]) => request<{ items: Invitation[] }>(`/events/${eventId}/invitations`, json('POST', { user_ids })),
  revoke: (eventId: number, userId: number) => request<{ items: Invitation[] }>(`/events/${eventId}/invitations/${userId}/revoke`, json('POST')),
  respond: (eventId: number, status: 'accepted' | 'declined') => request<EventDetail>(`/events/${eventId}/invitation`, json('PUT', { status })),
  dives: (occurrenceId: number) => request<{ items: LinkableDive[] }>(`/occurrences/${occurrenceId}/dives`),
  linkDive: (occurrenceId: number, diveId: number, on: boolean) =>
    request<{ items: LinkableDive[] }>(`/occurrences/${occurrenceId}/dives/${diveId}`, { method: on ? 'PUT' : 'DELETE' }),
  results: (eventId: number, summary = false) =>
    request<MeetResultsPage>(`/events/${eventId}/results${summary ? '?summary=true' : ''}`),
  previewResults: (eventId: number, file: Blob) => request<MeetPreview>(`/events/${eventId}/results/preview`, pdf('POST', file)),
  saveResults: (eventId: number, file: File) =>
    request<MeetResultsPage>(`/events/${eventId}/results?${new URLSearchParams({ name: file.name.slice(0, 200) })}`, pdf('PUT', file)),
  meetAccounts: (q: string, signal?: AbortSignal) =>
    request<{ items: MeetAccountCandidate[] }>(`/admin/meet-accounts?${new URLSearchParams({ q })}`, { signal }),
  /** Administrators: tie this person to an account in every meet (null = never link). */
  setResultLink: (entryId: number, user_id: number | null) => request<void>(`/results/entries/${entryId}/link`, json('PUT', { user_id })),
  clearResultLink: (entryId: number) => request<void>(`/results/entries/${entryId}/link`, { method: 'DELETE' }),
  deleteResults: (eventId: number) => request<void>(`/events/${eventId}/results`, { method: 'DELETE' }),
  roster: (clubId: number) => request<Roster>(`/clubs/${clubId}/members`),
  clubResources: (clubId: number) => request<Resource[]>(`/clubs/${clubId}/resources`),
  clubTrainingOpenings: (clubId: number) => request<ClubTrainingOpenings>(`/clubs/${clubId}/training-openings`),
  createTrainingOpening: (clubId: number, body: {
    eligible_group_id: number; competition_event_id?: number | null; label?: string | null
    starts_on?: string | null; ends_on?: string | null
  }) => request<TrainingOpening>(`/clubs/${clubId}/training-openings`, json('POST', body)),
  deleteTrainingOpening: (clubId: number, openingId: number) =>
    request<void>(`/clubs/${clubId}/training-openings/${openingId}`, { method: 'DELETE' }),
  eventTrainingOpenings: (eventId: number, afterClubId?: number | null) =>
    request<EventTrainingOpenings>(`/events/${eventId}/training-openings${afterClubId ? `?after_club_id=${afterClubId}` : ''}`),
  assignGroup: (clubId: number, user_id: number, group_id: number | null, effective_from: string) =>
    request<unknown>(`/clubs/${clubId}/group-assignment`, json('PUT', { user_id, group_id, effective_from })),
  updateMembership: (clubId: number, membershipId: number, body: { role?: Role; can_publish?: boolean; can_assign_groups?: boolean }) =>
    request<unknown>(`/clubs/${clubId}/memberships/${membershipId}`, json('PATCH', body)),
  endMembership: (clubId: number, membershipId: number) => request<unknown>(`/clubs/${clubId}/memberships/${membershipId}/end`, json('POST')),
  leaveClub: (clubId: number) => request<unknown>(`/clubs/${clubId}/leave`, json('POST')),
}

export interface SignupClub { id: number; name: string; short_name: string | null }

/** Clubs selectable at signup; [] when the calendar feature is off (404). */
export async function signupClubs(): Promise<SignupClub[]> {
  try {
    const response = await fetch('/api/v1/auth/signup-clubs', { credentials: 'same-origin' })
    if (!response.ok) return []
    const data = await response.json()
    return Array.isArray(data) ? data : []
  } catch { return [] }
}

export function newIdempotencyKey(): string {
  return typeof crypto !== 'undefined' && 'randomUUID' in crypto ? crypto.randomUUID() : `k-${Date.now()}-${Math.random().toString(36).slice(2)}`
}
