import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, expect, it, vi } from 'vitest'
import Compare from './Compare'
import { api } from '../services/api'

vi.mock('../services/api', () => ({ api: { get: vi.fn() } }))
vi.mock('../components/DiveVideoPlayer', () => ({ default: ({ videoUuid }: { videoUuid: string }) => <div data-testid="player">{videoUuid}<video /></div> }))
const dive = (id: number, performance: string, when: string) =>
  ({ id, dive_code: '105B', height: '3m', video_uuid: `video-${id}`, dive_datetime: when, performance })
beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.get).mockImplementation(async (url: string) =>
    ({ data: url.endsWith('/7') ? dive(7, 'M', '2026-09-12T10:00:00') : dive(9, 'G', '2026-12-12T10:00:00') }))
})
const open = (search: string) => render(<MemoryRouter initialEntries={[`/compare${search}`]}><Compare /></MemoryRouter>)

it('plays the two plongeons side by side, older first, with their words', async () => {
  open('?a=7&b=9')
  expect(await screen.findByRole('heading', { name: 'Then and now · 105B 3m' })).toBeInTheDocument()
  expect(screen.getAllByTestId('player').map(node => node.textContent)).toEqual(['video-7', 'video-9'])
  expect(screen.getByText('Medium')).toBeInTheDocument()
  expect(screen.getByText('Good')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Play both' })).toBeInTheDocument()
})
it('starts both videos, muted so an iPhone does not stop one', async () => {
  const started: HTMLMediaElement[] = []
  const play = vi.spyOn(HTMLMediaElement.prototype, 'play').mockImplementation(async function (this: HTMLMediaElement) { started.push(this) })
  const { container } = open('?a=7&b=9')
  fireEvent.click(await screen.findByRole('button', { name: 'Play both' }))
  const videos = [...container.querySelectorAll('video')]
  expect(videos).toHaveLength(2)
  expect(started).toEqual(videos)
  expect(videos.every(video => video.muted)).toBe(true)
  play.mockRestore()
})
it('says so when a plongeon cannot be opened', async () => {
  vi.mocked(api.get).mockRejectedValue(new Error('404'))
  open('?a=7&b=9')
  expect(await screen.findByText('These dives are not available.')).toBeInTheDocument()
})
it('ignores a malformed link', async () => {
  open('?a=x&b=9')
  expect(await screen.findByText('These dives are not available.')).toBeInTheDocument()
  expect(api.get).not.toHaveBeenCalled()
})
