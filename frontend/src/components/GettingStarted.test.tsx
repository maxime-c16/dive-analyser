import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import GettingStarted, { journeyKey, journeyOpen } from './GettingStarted'
import { installRoute } from '../services/installApp'
import type { AuthUser } from '../contexts/AuthContext'

const auth = vi.hoisted(() => ({ user: null as AuthUser | null, refresh: vi.fn() }))
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => auth }))
vi.mock('../services/notificationsApi', () => ({ getPushConfig: vi.fn().mockResolvedValue({ publicKey: '' }) }))
vi.mock('../services/communityApi', () => ({ uploadAvatar: vi.fn().mockResolvedValue({}) }))

const IPHONE_SAFARI = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1'
const IPHONE_CHROME = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/131.0 Mobile/15E148 Safari/604.1'
const INSTAGRAM = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 Instagram 350.0'
const ANDROID_FIREFOX = 'Mozilla/5.0 (Android 14; Mobile; rv:133.0) Gecko/133.0 Firefox/133.0'
const MAC = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Safari/605.1.15'

const member = (overrides: Partial<AuthUser> = {}): AuthUser => ({
  user_id: 26, email: 'new@example.test', display_name: 'New', role: 'friend', is_admin: false,
  divers: [], avatar_url: null, ...overrides,
} as AuthUser)

const renderJourney = (path = '/dives') => render(<MemoryRouter initialEntries={[path]}><GettingStarted /></MemoryRouter>)

afterEach(() => { localStorage.clear(); auth.user = null })

describe('installRoute', () => {
  it('picks the right way to add the app to the home screen', () => {
    expect(installRoute(IPHONE_SAFARI)).toBe('iosSafari')
    expect(installRoute(IPHONE_CHROME)).toBe('iosOtherBrowser')
    expect(installRoute(INSTAGRAM)).toBe('inAppBrowser')
    expect(installRoute(ANDROID_FIREFOX)).toBe('androidManual')
    expect(installRoute(MAC, 0)).toBe('desktop')
    expect(installRoute(MAC, 5)).toBe('iosSafari')
  })
})

describe('GettingStarted', () => {
  it('shows members their progress and inline actions, and stays hidden once closed', async () => {
    auth.user = member({ avatar_url: '/a.png' })
    const { unmount } = renderJourney()
    expect(screen.getByRole('heading', { level: 2 })).toBeTruthy()
    expect(screen.getByText('1 of 3 steps done')).toBeTruthy()
    // The first unfinished step is open; the others are folded rows.
    expect(screen.getByRole('button', { name: /Turn on notifications/ }).getAttribute('aria-expanded')).toBe('true')
    expect(screen.queryByRole('link')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /Explore/ }))
    fireEvent.click(screen.getByRole('link', { name: 'Open For You' }))
    await waitFor(() => expect(screen.getByText('2 of 3 steps done')).toBeTruthy())
    fireEvent.click(screen.getByRole('button', { name: 'Hide' }))
    expect(screen.queryByRole('heading', { level: 2 })).toBeNull()
    expect(journeyOpen(auth.user)).toBe(false)
    unmount()
    renderJourney()
    expect(screen.queryByRole('heading', { level: 2 })).toBeNull()
    renderJourney('/dives?onboarding=1')
    expect(screen.getByRole('heading', { level: 2 })).toBeTruthy()
    expect(localStorage.getItem(journeyKey(26, 'hidden'))).toBeNull()
  })

  it('asks iPhone members to install the app before turning on notifications', async () => {
    auth.user = member()
    const agent = vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue(IPHONE_SAFARI)
    renderJourney()
    expect(screen.getByText('0 of 4 steps done')).toBeTruthy()
    expect(screen.getByText(/Add to Home Screen/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /Turn on notifications/ }))
    await waitFor(() => expect(screen.getByText(/Add the app to your Home Screen first/)).toBeTruthy())
    agent.mockRestore()
  })

  it('is not shown to administrators unless reopened', () => {
    auth.user = member({ is_admin: true })
    const { unmount } = renderJourney()
    expect(screen.queryByRole('heading', { level: 2 })).toBeNull()
    expect(journeyOpen(auth.user)).toBe(false)
    unmount()
    renderJourney('/dives?onboarding=1')
    expect(screen.getByRole('heading', { level: 2 })).toBeTruthy()
  })
})
