import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ReactionTray from './ReactionTray'
import ReactionTicker, { TICKER_INTERVAL_MS } from './ReactionTicker'
import { quickReactions, recentReactions, rememberReaction } from './reactionCatalog'
import type { RecentItem, Social } from './useDiveSocial'

const social: Social = { liked: false, like_count: 0, comment_count: 0, reactions: { trou: { count: 2, mine: true } } }

beforeEach(() => localStorage.clear())
afterEach(() => { vi.useRealTimers() })

it('offers eight reactions that fit the rating, your last ones first', () => {
  expect(quickReactions('G', []).map((r) => r.kind)).toEqual(['trou', 'propre', 'hauteur', 'slay', 'valide', 'poster', 'tiktok', 'pointes'])
  expect(quickReactions('F', [])[0].kind).toBe('pont')
  rememberReaction('chips')
  rememberReaction('caca')
  expect(recentReactions()).toEqual(['caca', 'chips'])
  const kinds = quickReactions('G').map((r) => r.kind)
  expect(kinds.slice(0, 3)).toEqual(['caca', 'chips', 'trou'])
  expect(kinds).toHaveLength(8)
})

it('sends a reaction in one tap and a free word as a comment', async () => {
  const onReact = vi.fn()
  const onSay = vi.fn().mockResolvedValue(true)
  const onClose = vi.fn()
  render(<ReactionTray social={social} performance="G" busy={false} onReact={onReact} onSay={onSay} onClose={onClose} />)
  const quick = screen.getAllByRole('button', { name: /Un trou/ })[0]
  expect(quick).toHaveAttribute('aria-pressed', 'true')
  fireEvent.click(screen.getAllByRole('button', { name: /La hauteur/ })[0])
  expect(onReact).toHaveBeenCalledWith('hauteur')

  fireEvent.change(screen.getByRole('textbox', { name: 'A word' }), { target: { value: 'le soleil 🤩' } })
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Send' })) })
  expect(onSay).toHaveBeenCalledWith('le soleil 🤩')
  expect(onClose).toHaveBeenCalled()
})

it('browses the whole set by group', () => {
  render(<ReactionTray social={social} performance={null} busy={false} onReact={vi.fn()} onSay={vi.fn()} onClose={vi.fn()} />)
  fireEvent.click(screen.getByRole('tab', { name: 'Mental' }))
  expect(within(screen.getByRole('tabpanel', { name: 'Mental' })).getAllByRole('button')).toHaveLength(6)
})

it('moves between groups with the arrow keys and closes on Escape', () => {
  const onClose = vi.fn()
  render(<ReactionTray social={social} performance={null} busy={false} onReact={vi.fn()} onSay={vi.fn()} onClose={onClose} />)
  const tabs = screen.getAllByRole('tab')
  expect(tabs[0]).toHaveAttribute('tabindex', '0')
  tabs[0].focus()
  fireEvent.keyDown(tabs[0], { key: 'ArrowRight' })
  expect(tabs[1]).toHaveAttribute('aria-selected', 'true')
  expect(tabs[1]).toHaveFocus()
  fireEvent.keyDown(tabs[1], { key: 'ArrowLeft' })
  expect(tabs[0]).toHaveFocus()
  fireEvent.keyDown(document, { key: 'Escape' })
  expect(onClose).toHaveBeenCalled()
})

const recent: RecentItem[] = [
  { type: 'reaction', kind: 'trou', user_id: 2, name: 'Tom', at: '2026-12-15T10:02:00Z' },
  { type: 'comment', comment_id: 9, body: 'le soleil 🤩', user_id: 3, name: 'Jade', at: '2026-12-15T10:01:00Z' },
  { type: 'reaction', kind: 'propre', user_id: 1, name: 'Maxime', at: '2026-12-15T10:00:00Z' },
]

it('stacks who reacted and turns the stack, one person and their latest reaction or word at a time', () => {
  vi.useFakeTimers()
  const onOpen = vi.fn()
  const { container } = render(<ReactionTicker recent={recent} meId={1} onOpen={onOpen} />)
  const ticker = screen.getByRole('button')
  const line = () => container.querySelector('.reaction-ticker-line')
  const front = () => container.querySelector('.reaction-orbit-face[data-slot="0"]')
  expect(container.querySelectorAll('.reaction-orbit-face')).toHaveLength(3)
  expect(line()).toHaveTextContent('Tom Un trou +2')
  expect(container.querySelector('.reaction-ticker-badge')).toHaveTextContent('🕳️')
  expect(front()).toHaveTextContent('TO')
  act(() => { vi.advanceTimersByTime(TICKER_INTERVAL_MS) })
  expect(line()).toHaveTextContent('Jade « le soleil 🤩 »')
  expect(container.querySelector('.reaction-ticker-badge')).toHaveTextContent('💬')
  // Tom went round to the back of the stack.
  expect(container.querySelector('.reaction-orbit-face[data-slot="2"]')).toHaveTextContent('TO')
  act(() => { vi.advanceTimersByTime(TICKER_INTERVAL_MS) })
  expect(line()).toHaveTextContent('You Propre')
  fireEvent.click(ticker)
  expect(onOpen).toHaveBeenCalledWith(recent[2], ticker)
})

it('keeps one face still when one person reacted', () => {
  vi.useFakeTimers()
  const { container } = render(<ReactionTicker recent={[recent[0]]} onOpen={vi.fn()} />)
  act(() => { vi.advanceTimersByTime(TICKER_INTERVAL_MS * 3) })
  expect(container.querySelector('.reaction-ticker-line')).toHaveTextContent('Tom Un trou')
  expect(container.querySelector('.reaction-ticker-more')).toBeNull()
})

it('shows nothing before anyone reacted', () => {
  const { container } = render(<ReactionTicker recent={[]} onOpen={vi.fn()} />)
  expect(container).toBeEmptyDOMElement()
})
