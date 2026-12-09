import i18n from '../i18n'
import React, { useRef, useState } from 'react'
import { useModalOverlay } from '../utils/overlays'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import { WhatsNewProvider, WhatsNewButton, parseManifest } from './WhatsNew'
import { storeBootstrapSeed } from '../services/bootstrap'

vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { user_id: 42 } }) }))
const key = 'dive-analyser:updates:v1:42'
const note = { id: 'first', date: '2026-10-05', title: 'First improvement', body: 'The first description.' }
const second = { ...note, id: 'second', title: 'Second improvement' }
const manifest = (notes = [note]) => ({ schema: 1, version: '', frontend_sha: 'a'.repeat(40), notes })
let current = manifest()
function mount() { return render(<WhatsNewProvider><WhatsNewButton /><button>Workspace action</button></WhatsNewProvider>) }

beforeEach(() => {
  const values = new Map<string, string>()
  vi.stubGlobal('localStorage', { getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => { values.set(key, value) }, clear: () => values.clear() })
  current = manifest()
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => current })))
  Object.defineProperty(navigator, 'locks', { configurable: true, value: { request: async (_: string, callback: () => unknown) => callback() } })
})
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

describe('update hints', () => {
  it('groups updates and persists dismissal across reloads and redeploys', async () => {
    current = manifest([note, second])
    const view = mount()
    await screen.findByRole('status')
    expect(screen.getAllByRole('status')).toHaveLength(1)
    expect(screen.getByRole('button', { name: i18n.t('whatsNew.seeWhatsNew') })).toBeInTheDocument()
    expect(screen.queryByText('2 improvements are ready to explore.')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss update notification' }))
    expect(JSON.parse(localStorage.getItem(key)!).seen).toEqual(['first', 'second'])
    view.unmount(); mount()
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2))
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: "What's new" }))
    expect(screen.getByRole('dialog')).toHaveTextContent(note.body)
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('does not spam successive deployments and freezes the open history', async () => {
    mount(); await screen.findByRole('status')
    fireEvent.click(screen.getByRole('button', { name: i18n.t('whatsNew.seeWhatsNew') }))
    expect(screen.getByRole('dialog')).toHaveTextContent(note.title)
    current = manifest([second, note])
    await act(async () => { window.dispatchEvent(new Event('focus')) })
    expect(screen.getByRole('dialog')).not.toHaveTextContent(second.title)
    fireEvent.click(screen.getByRole('button', { name: 'Close update details' }))
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    expect(JSON.parse(localStorage.getItem(key)!).seen).toEqual(['first'])
    expect(screen.getByLabelText('Unread updates')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: "What's new" }))
    expect(screen.getByRole('dialog')).toHaveTextContent(second.title)
  })

  it('synchronizes dismissal from another tab', async () => {
    mount(); await screen.findByRole('status')
    localStorage.setItem(key, JSON.stringify({ seen: ['first'], lastShown: Date.now() }))
    fireEvent(window, new StorageEvent('storage', { key }))
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
  })

  it('shows only newly arrived notes after the cooldown expires', async () => {
    localStorage.setItem(key, JSON.stringify({ seen: ['first'], lastShown: Date.now() - 86_400_001 }))
    current = manifest([second, note])
    mount(); await screen.findByRole('status')
    expect(screen.getByRole('status')).toHaveTextContent(second.title)
    expect(screen.getByRole('status')).not.toHaveTextContent(note.title)
  })

  it('removes an ineligible hint on rollback without resetting the cooldown', async () => {
    mount(); await screen.findByRole('status')
    const claimed = localStorage.getItem(key)
    current = manifest([])
    await act(async () => { window.dispatchEvent(new Event('focus')) })
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    expect(localStorage.getItem(key)).toEqual(claimed)
    current = manifest()
    await act(async () => { window.dispatchEvent(new Event('focus')) })
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
  })

  it('keeps manual history when storage is unavailable', async () => {
    vi.spyOn(localStorage, 'getItem').mockImplementation(() => { throw new Error('blocked') })
    mount(); await waitFor(() => expect(fetch).toHaveBeenCalled())
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: "What's new" }))
    expect(screen.getByRole('dialog')).toHaveTextContent(note.title)
  })

  it('suppresses hints during video playback', async () => {
    const video = document.createElement('video')
    Object.defineProperty(video, 'paused', { value: false })
    document.body.append(video)
    mount(); await waitFor(() => expect(fetch).toHaveBeenCalled())
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    video.remove()
  })

  it('rejects malformed and duplicate notes', () => {
    expect(parseManifest(manifest([note, note]))).toBeNull()
    expect(parseManifest({ schema: 2, notes: [] })).toBeNull()
    expect(parseManifest(manifest([{ ...note, body: 'x'.repeat(601) }]))).toBeNull()
  })

  it('shows the release version in the panel header', async () => {
    current = { ...manifest(), version: 'v1.2.3' }
    mount(); await screen.findByRole('status')
    fireEvent.click(screen.getByRole('button', { name: "See what's new" }))
    expect(screen.getByRole('dialog')).toHaveTextContent('Version v1.2.3')
  })

  it('features the latest update and expands older entries on demand', async () => {
    const middle = { ...note, id: 'middle', date: '2026-10-01', title: 'Middle improvement', body: 'The middle description.' }
    const older = { ...note, id: 'older', date: '2026-09-20', title: 'Older improvement', body: 'The older description.' }
    current = manifest([note, middle, older])
    mount()
    await screen.findByRole('status')
    fireEvent.click(screen.getByRole('button', { name: "See what's new" }))
    expect(screen.getByRole('dialog')).toHaveTextContent(i18n.t('whatsNew.latestUpdate'))
    expect(screen.getByText('The first description.')).toBeInTheDocument()
    // Older notes collapse to date + title rows; bodies stay out of the tree.
    expect(screen.queryByText('The older description.')).not.toBeInTheDocument()
    const row = screen.getByRole('button', { name: /Older improvement/ })
    expect(row).toHaveAttribute('aria-expanded', 'false')
    expect(row).toHaveAttribute('aria-controls', 'update-note-older')
    fireEvent.click(row)
    expect(row).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText('The older description.')).toBeInTheDocument()
    // Accordion: opening another row collapses the first, re-clicking closes it.
    fireEvent.click(screen.getByRole('button', { name: /Middle improvement/ }))
    expect(screen.getByText('The middle description.')).toBeInTheDocument()
    expect(screen.queryByText('The older description.')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Middle improvement/ }))
    expect(screen.queryByText('The middle description.')).not.toBeInTheDocument()
  })
})


it('does not claim an automatic hint behind a registered overlay, then permits it on the next refresh', async () => {
  function Surface() {
    const [open, setOpen] = useState(true)
    const ref = useRef<HTMLDivElement>(null)
    useModalOverlay(ref, { enabled: open, onClose: () => setOpen(false) })
    return open ? <div ref={ref} tabIndex={-1} role="dialog"><button onClick={() => setOpen(false)}>close fixture</button></div> : null
  }
  render(<WhatsNewProvider><WhatsNewButton /><Surface /></WhatsNewProvider>)
  await waitFor(() => expect(fetch).toHaveBeenCalled())
  expect(screen.queryByRole('status', { hidden: true })).toBeNull()
  expect(localStorage.getItem(key)).toBeNull()
  fireEvent.click(screen.getByText('close fixture'))
  await act(async () => { window.dispatchEvent(new Event('focus')) })
  expect(await screen.findByRole('status')).toHaveTextContent(note.title)
})

it('translates the Evaluations hint and history while retaining note IDs and other note text', async () => {
  const evaluations = { ...note, id: 'evaluations-today-hub', title: "Evaluations drop you straight into today's dives", body: 'Published English description.' }
  current = manifest([evaluations])
  await act(async () => { await i18n.changeLanguage('fr') })
  try {
    mount()
    expect(await screen.findByRole('status')).toHaveTextContent('Les Évaluations vous accueillent avec les plongeons du jour')
    fireEvent.click(screen.getByRole('button', { name: i18n.t('whatsNew.seeWhatsNew') }))
    expect(screen.getByRole('dialog')).toHaveTextContent('reprendre là où vous en étiez')
    expect(JSON.parse(localStorage.getItem(key)!).seen).toEqual(['evaluations-today-hub'])
    await act(async () => { await i18n.changeLanguage('en') })
    expect(screen.getByRole('dialog')).toHaveTextContent(evaluations.title)
    fireEvent.keyDown(document, { key: 'Escape' })
    current = manifest([note, evaluations])
    await act(async () => { window.dispatchEvent(new Event('focus')); await i18n.changeLanguage('fr') })
    fireEvent.click(screen.getByRole('button', { name: i18n.t('whatsNew.buttonAria') }))
    expect(screen.getByRole('dialog')).toHaveTextContent(note.title)
    expect(screen.getByRole('dialog')).toHaveTextContent(note.body)
  } finally { await act(async () => { await i18n.changeLanguage('en') }) }
})

it('reads the first manifest from the session bootstrap', async () => {
  storeBootstrapSeed(42, { updates: manifest([second]) })
  mount()
  expect(await screen.findByRole('status')).toBeInTheDocument()
  expect(fetch).not.toHaveBeenCalled()
})
