import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import PushWelcomePrompt from './PushWelcomePrompt'
import { getPushConfig, savePushSubscription } from '../services/notificationsApi'

vi.mock('../services/notificationsApi', () => ({
  getPushConfig: vi.fn(),
  savePushSubscription: vi.fn(),
}))

const requestPermission = vi.fn<[], Promise<NotificationPermission>>()

beforeEach(() => {
  vi.stubGlobal('PushManager', class {})
  vi.stubGlobal('Notification', { permission: 'default', requestPermission })
  const subscription = {
    endpoint: 'https://push.example.test/device',
    toJSON: () => ({ keys: { p256dh: 'public', auth: 'auth' } }),
  }
  const registration = {
    pushManager: {
      getSubscription: vi.fn().mockResolvedValue(null),
      subscribe: vi.fn().mockResolvedValue(subscription),
    },
  }
  Object.defineProperty(navigator, 'serviceWorker', {
    configurable: true,
    value: {
      getRegistration: vi.fn().mockResolvedValue(registration),
      register: vi.fn().mockResolvedValue(registration),
    },
  })
  vi.mocked(getPushConfig).mockResolvedValue({ publicKey: 'dGVzdA' })
  requestPermission.mockResolvedValue('granted')
})

afterEach(() => {
  Reflect.deleteProperty(navigator, 'serviceWorker')
  localStorage.clear()
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('PushWelcomePrompt', () => {
  it('only requests native permission from the activation click', async () => {
    render(<PushWelcomePrompt accountId={1} />)
    const enable = await screen.findByRole('button', { name: 'Enable notifications' })
    expect(requestPermission).not.toHaveBeenCalled()
    fireEvent.click(enable)
    expect(requestPermission).toHaveBeenCalledOnce()
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(savePushSubscription).toHaveBeenCalledOnce()
  })

  it('remembers Later across openings for this account', async () => {
    const { unmount } = render(<PushWelcomePrompt accountId={1} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Later' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(requestPermission).not.toHaveBeenCalled()
    unmount()

    render(<PushWelcomePrompt accountId={1} />)
    expect(getPushConfig).toHaveBeenCalledOnce()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it.each(['denied', 'granted'])('skips the invitation when native permission is %s', permission => {
    vi.stubGlobal('Notification', { permission, requestPermission })
    render(<PushWelcomePrompt accountId={1} />)
    expect(getPushConfig).not.toHaveBeenCalled()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('skips the invitation when push is disabled on the server', async () => {
    vi.mocked(getPushConfig).mockResolvedValue({ publicKey: '' })
    await act(async () => { render(<PushWelcomePrompt accountId={1} />) })
    expect(getPushConfig).toHaveBeenCalledOnce()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })
})
