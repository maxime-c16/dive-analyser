/**
 * Full-document navigation, used only after a flow that just submitted
 * credentials (sign-in, registration, invite redemption, shared-session
 * onboarding).
 *
 * Why a reload instead of a client-side route change: password-manager
 * extensions capture the values typed into a login form in their content
 * script, and that capture lives for the lifetime of the DOCUMENT. This app
 * is an SPA, so a `navigate()` after sign-in keeps the same document and the
 * captured credentials: every later in-app form submission then re-offers
 * "save login" for them while the user is already authenticated (the
 * recurring Bitwarden prompt reported on video pages). Ending the sign-in
 * flow with a full document load drops the capture, while the save prompt
 * for the genuine sign-in itself is queued by the extension and still
 * appears. The end URL and auth state are identical either way.
 */
export function replaceDocument(url: string): void {
  window.location.replace(url)
}
