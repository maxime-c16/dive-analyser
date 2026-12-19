/**
 * True when the page behind this one in the tab is where the user came from,
 * so a back control can return there (a profile, a message, the Codes view…)
 * instead of to a fixed parent.
 *
 * React Router numbers its browser history entries from 0
 * (`history.state.idx`): a page opened from a deep link, a push notification
 * or a new tab sits at 0 with nothing of ours behind it. A page reached from
 * the mobile tab bar (which restores the tab's last page, `mobileTabRestore`)
 * has another tab behind it, not its parent: both fall back to the parent.
 */
export function canGoBackInApp(state?: unknown): boolean {
  if (state && typeof state === 'object' && 'mobileTabRestore' in state) return false
  const index: unknown = window.history.state?.idx
  return typeof index === 'number' && Number.isSafeInteger(index) && index > 0
}
