import type { Location } from 'react-router-dom'

/**
 * Where a visitor of the sign-in page was heading: `?next=` or the address the
 * guard bounced (router state), else home. Only an address inside the app.
 */
export function signInDestination(location: Pick<Location, 'search' | 'state'>): string {
  const from = (location.state as { from?: unknown } | null)?.from
  return [new URLSearchParams(location.search).get('next'), from]
    .find((path): path is string => typeof path === 'string' && /^\/(?![/\\])/.test(path)) ?? '/'
}
