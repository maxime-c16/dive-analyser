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
  let target: URL
  try {
    // Resolve against the app origin and compare ORIGINS, not strings:
    // browsers treat '\' as '/' in special-scheme URLs, so "/\evil.com" and
    // "//evil.com" parse as a foreign host even though the string starts
    // with '/'. Anything that leaves the app falls back to the library.
    target = new URL(url, window.location.origin)
  } catch {
    window.location.replace('/')
    return
  }
  window.location.replace(target.origin === window.location.origin ? target.href : '/')
}
