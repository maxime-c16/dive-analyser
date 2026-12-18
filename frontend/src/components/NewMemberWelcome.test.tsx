import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import NewMemberWelcome, { isNewMember, welcomeKey } from './NewMemberWelcome'
import type { AuthUser } from '../contexts/AuthContext'

const auth = vi.hoisted(() => ({ user: null as AuthUser | null }))
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: auth.user }) }))

const DAY = 24 * 60 * 60 * 1000
const member = (overrides: Partial<AuthUser> = {}): AuthUser => ({
  user_id: 26, email: 'new@example.test', display_name: 'New', role: 'friend', is_admin: false,
  divers: [{ diver_id: 60, access_kind: 'OWNER' }], created_at: new Date(Date.now() - DAY).toISOString(),
  ...overrides,
} as AuthUser)

afterEach(() => { localStorage.clear(); auth.user = null })

const renderCard = () => render(<MemoryRouter><NewMemberWelcome /></MemoryRouter>)

describe('NewMemberWelcome', () => {
  it('shows three steps to a new member and stays closed once dismissed', () => {
    auth.user = member()
    const { unmount } = renderCard()
    const links = screen.getAllByRole('link')
    expect(links.map(link => link.getAttribute('href'))).toEqual(['/dives/for-you', '/dives?scope=self', '/account'])
    fireEvent.click(screen.getByRole('button', { name: 'Got it' }))
    expect(screen.queryByRole('region')).toBeNull()
    expect(localStorage.getItem(welcomeKey(26))).toBe('1')
    unmount()
    renderCard()
    expect(screen.queryAllByRole('link')).toHaveLength(0)
  })

  it('is only for recent, non-admin accounts', () => {
    const now = Date.now()
    expect(isNewMember(member(), now)).toBe(true)
    expect(isNewMember(member({ created_at: new Date(now - 15 * DAY).toISOString() }), now)).toBe(false)
    expect(isNewMember(member({ is_admin: true }), now)).toBe(false)
    expect(isNewMember(member({ created_at: null }), now)).toBe(false)
    expect(isNewMember(null, now)).toBe(false)
  })
})
