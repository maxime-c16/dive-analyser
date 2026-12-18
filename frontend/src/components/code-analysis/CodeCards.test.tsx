import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { expect, it, vi } from 'vitest'
import CodeCards from './CodeCards'
import type { CodeSummary } from '../../services/codeSummariesApi'
import '../../i18n'

vi.mock('../DiveThumbnail', () => ({ default: () => null }))

const code: CodeSummary = {
  dive_code: '401B', analytics: true, attempt_count: 5, scored_count: 5, session_count: 3,
  average: 7.1, median: 7, best: 8.7, success_rate: 0.8,
  first_attempt_at: '2026-11-01T10:00:00Z', last_attempt_at: '2026-12-16T10:00:00Z',
  heights: ['3m'], ratings: { G: 4, M: 1 }, trend: null, spark: [7, 8], months: {},
  recent: [{ id: 12, performance: 'G', score: 8.7, dive_datetime: '2026-12-16T10:00:00Z' }] as CodeSummary['recent'], latest: { id: 9, dive_code: '401B', dive_datetime: '2026-12-16T10:00:00Z', video_uuid: null, thumb_url: null, thumbhash: null, animated_url: null } as CodeSummary['latest'],
}

function Where() {
  const location = useLocation()
  return <div>at {location.pathname}{location.search}</div>
}

function renderCard(onOpenClip = vi.fn()) {
  const rendered = render(<MemoryRouter initialEntries={['/divers/7']}>
    <Routes>
      <Route path="/divers/7" element={<CodeCards codes={[code]} sort="recent" onSort={() => {}} onOpenClip={onOpenClip} diverId={7} />} />
      <Route path="*" element={<Where />} />
    </Routes>
  </MemoryRouter>)
  return { ...rendered, onOpenClip }
}

it('makes the whole card one link to the code analysis', () => {
  const { container } = renderCard()
  // The title link stretches over the card (CSS ::after); nothing else on it but the chips is interactive.
  expect(container.querySelectorAll('.ca-code-card a, .ca-code-card button:not(.ca-chip)')).toHaveLength(1)
  fireEvent.click(container.querySelector('.ca-code-link')!)
  expect(screen.getByText('at /dives/analysis/401B?diver=7')).toBeInTheDocument()
})

it('opens only the clip from a score chip', () => {
  const { container, onOpenClip } = renderCard()
  fireEvent.click(container.querySelector('.ca-chip')!)
  expect(onOpenClip).toHaveBeenCalledWith(12)
  expect(screen.queryByText(/^at /)).not.toBeInTheDocument()
})
