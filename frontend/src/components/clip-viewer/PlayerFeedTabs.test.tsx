import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { PlayerFeedTabs, PlayerShell } from './PlayerFeedTabs'

it('the tapped tab turns active at once, before the other feed opens', () => {
  const onSelect = vi.fn()
  render(<PlayerFeedTabs active="forYou" onSelect={onSelect} />)
  const [forYou, mine] = screen.getAllByRole('button')
  expect(forYou).toHaveAttribute('aria-current', 'page')
  fireEvent.click(mine)
  expect(mine).toHaveAttribute('aria-current', 'page')
  expect(forYou).not.toHaveAttribute('aria-current')
  expect(onSelect).toHaveBeenCalledWith('mine')
  fireEvent.click(mine)
  expect(onSelect).toHaveBeenCalledTimes(1)
})

it('the shell keeps the player header and tabs while a feed loads', () => {
  const onSelect = vi.fn()
  const onClose = vi.fn()
  render(<PlayerShell active="mine" onSelect={onSelect} onClose={onClose} message="Loading" />)
  expect(screen.getByRole('status')).toHaveTextContent('Loading')
  const tabs = screen.getByRole('navigation')
  expect(tabs.querySelector('[aria-current="page"]')).toHaveAttribute('data-tab', 'mine')
  fireEvent.click(tabs.querySelector('[data-tab="forYou"]')!)
  expect(onSelect).toHaveBeenCalledWith('forYou')
})
