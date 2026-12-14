import { api } from './api'
import { routeRead } from './routeRead'
import { getMemberDirectory } from './communityApi'
import { warmIntentData } from './intentCache'

export function navigationRead<T>(url: string, params?: Record<string, string | number>) {
  const key = JSON.stringify([url, Object.entries(params ?? {}).sort(([a], [b]) => a.localeCompare(b))])
  return routeRead(key, async () => (await api.get<T>(url, params ? { params } : undefined)).data)
}

export const communityDirectory = routeRead('community:directory', () => getMemberDirectory())

export function warmNavigationData(path: string, diverScope: 'self' | 'all') {
  if (path === '/journey') {
    navigationRead('/api/v1/journey').warm()
    navigationRead('/api/v1/journey/milestones', { min_significance: 1 }).warm()
  }
  if (path === '/community') communityDirectory.warm()
  if (path === '/triage') {
    // The mutable queue gets only a one-use handoff for its default view.
    const service = import('./clipTriageApi')
    warmIntentData('triage:summary', async () => (await service).getClipTriageSummary())
    warmIntentData('triage:pending', async () => (await service).listClipTriageCandidates({
      tab: 'pending', session_id: null, diver_id: null, chronological: false, group_by_diver: false, limit: 50,
    }))
  }
  const urls = path === '/analytics' ? [
    '/api/v1/analytics/monthly', '/api/v1/analytics/by-height',
    '/api/v1/analytics/by-direction', '/api/v1/analytics/trending?limit=10',
  ] : path === '/dashboard' ? [
    '/api/v1/analytics/overall', '/api/v1/analytics/monthly',
    '/api/v1/analytics/by-height', '/api/v1/analytics/by-direction',
    '/api/v1/sessions?limit=100',
  ] : []
  for (const url of urls) navigationRead(url).warm()
  if (path === '/sessions') navigationRead('/api/v1/sessions', { limit: 50, diver_scope: diverScope }).warm()
}
