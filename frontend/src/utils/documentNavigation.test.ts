import { describe, it, expect, vi, afterEach } from 'vitest'

/**
 * The full-document navigation after a credential flow must never leave the
 * app's origin: browsers treat '\' as '/' in special-scheme URLs, so a
 * redirect target like "/\evil.com" (percent-encoded "%5C") parses as a
 * foreign host even though the string starts with '/'. The guard resolves the
 * destination against the app origin and falls back to the library.
 */
const replace = vi.fn()

vi.stubGlobal('window', {
  location: { origin: 'https://app.test', replace },
})

import { replaceDocument } from './documentNavigation'

afterEach(() => {
  replace.mockClear()
})

describe('replaceDocument (open-redirect guard)', () => {
  it('navigates to same-origin relative paths', () => {
    replaceDocument('/dives')
    expect(replace).toHaveBeenCalledWith('https://app.test/dives')
  })

  it('navigates to same-origin absolute URLs', () => {
    replaceDocument('https://app.test/dives?tab=community')
    expect(replace).toHaveBeenCalledWith('https://app.test/dives?tab=community')
  })

  it('falls back to the library for a backslash protocol-relative trick', () => {
    replaceDocument('/\\evil.com')
    expect(replace).toHaveBeenCalledWith('/')
  })

  it('falls back to the library for the percent-encoded ?next trick, as decoded by the page', () => {
    // The page reads ?next=/%5Cevil.com with URLSearchParams, which decodes
    // %5C to '\' before the guard runs — the decoded form is foreign.
    const requested = new URLSearchParams('?next=/%5Cevil.com').get('next') ?? '/'
    replaceDocument(requested)
    expect(replace).toHaveBeenCalledWith('/')
  })

  it('falls back to the library for a protocol-relative host', () => {
    replaceDocument('//evil.com')
    expect(replace).toHaveBeenCalledWith('/')
  })

  it('falls back to the library for a foreign absolute URL', () => {
    replaceDocument('https://evil.com/phish')
    expect(replace).toHaveBeenCalledWith('/')
  })
})
