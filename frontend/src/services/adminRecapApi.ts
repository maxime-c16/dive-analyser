type Actors = { count: number; people: number; top_share: number }

export type RecapFigures = {
  month: string
  members: { accounts: number; new: number; active: number; weekly_active: number[]; dormant: string[] }
  content: { clips: number; triaged: number; synchro_reviewed: number; moments: number; moment_kinds: Record<string, number> }
  social: { reactions: Actors; likes: Actors; comments: Actors; messages: Actors }
  emails: { by_kind: Record<string, { sent: number; failed: number }>; returned_48h: number | null }
  for_you: { visits: number; watched_per_visit: number; hides: number }
}

export type MonthlyRecap = { current: RecapFigures; previous: RecapFigures }

/** Administration > Recap: a month's figures and the month before (last month by default). */
export async function getMonthlyRecap(month?: string): Promise<MonthlyRecap> {
  const query = month ? `?month=${encodeURIComponent(month)}` : ''
  const response = await fetch(`/api/v1/admin/recap${query}`, { credentials: 'same-origin', cache: 'no-store' })
  if (!response.ok) throw new Error(`recap ${response.status}`)
  return response.json() as Promise<MonthlyRecap>
}
