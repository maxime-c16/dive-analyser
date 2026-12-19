import React from 'react'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { BrowserRouter, MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { beforeEach, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import CodeAnalysis from './CodeAnalysis'
import { getCodeAttemptsResult, getCodeSummaries } from '../services/codeSummariesApi'

const auth = vi.hoisted(() => ({ user: null as any }))
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => auth }))
vi.mock('../components/code-analysis/TechniqueWorkspace', async () => {
  const { default: CorrectionScores } = await import('../components/code-analysis/CorrectionScores')
  const fixture = {
    id: 1, label: 'Keep the head neutral', start_at: '2026-01-01T00:00:00', start_id: 0,
    end_at: '2026-02-01T00:00:00', end_id: 0, uncertain_until: null,
  }
  return {
    default: ({ scores }: { scores?: import('../components/code-analysis/CorrectionScores').ScorePanel }) => <>
      {scores?.header}{scores?.corrections ? <CorrectionScores {...scores.corrections} corrections={[fixture]} /> : scores?.content}
      <button>Record test technique</button>
    </>,
  }
})

vi.mock('../services/codeSummariesApi', () => ({
  getCodeAttempts: vi.fn(), getCodeSummaries: vi.fn(),
  getCodeAttemptsResult: vi.fn(() => Promise.resolve({ items: [], capped: false })),
  peekCodeAttemptsResult: vi.fn(() => null), peekCodeAttempts: vi.fn(() => null), peekCodeSummaries: vi.fn(() => null), clearCodeSummaryCache: vi.fn(),
}))
vi.mock('../components/clip-viewer/ClipViewer', () => ({
  default: ({ attempt, onAnalyse }: { attempt: { id: number }; onAnalyse: (attempt: { id: number }) => void }) =>
    <div role="dialog">Viewer {attempt.id}<button type="button" onClick={() => onAnalyse(attempt)}>Analysis</button></div>,
}))

const day = (offset: number) => new Date(Date.now() - offset * 86_400_000).toISOString().slice(0, 19)
const performances = ['M', 'G', 'M', 'B', 'G', 'P', 'M', 'G', 'M', 'F', 'G', 'M']
const attempts = performances.map((performance, index) => ({
  id: index + 1, dive_code: '5122D', performance, performance_numeric: 0, height: index === 3 ? '3m' : '1m',
  dive_datetime: day(60 - index * 5), session_id: Math.floor(index / 2) + 1, is_lineup: false, is_sync: false,
  platform_type: 'springboard', position: 'D', official_dd: 1.9, video_uuid: `uuid-${index + 1}`,
}))

function Location() { return <output data-testid="location">{useLocation().search}</output> }
function renderPage(entry: string) {
  return render(<MemoryRouter initialEntries={[entry]}><Routes>
    <Route path="/dives/analysis/:diveCode" element={<><CodeAnalysis /><Location /></>} />
    <Route path="/dives" element={<div>Library</div>} />
  </Routes></MemoryRouter>)
}

beforeEach(() => {
  auth.user = null
  vi.mocked(getCodeAttemptsResult).mockResolvedValue({ items: attempts as never, capped: false })
  vi.mocked(getCodeSummaries).mockResolvedValue({ generated_at: day(0), codes: [], activity: {} } as never)
})

it('offers Corrections as the third Scores mode and restores the dives view', async () => {
  auth.user = { user_id: 1, is_admin: true }
  renderPage('/dives/analysis/5122D')
  await userEvent.click(await screen.findByRole('button', { name: 'Before / after' }))
  expect(screen.getByText('Keep the head neutral')).toBeInTheDocument()
  expect(screen.getByTestId('location')).toHaveTextContent('mode=corrections')
  await userEvent.click(screen.getByRole('button', { name: 'Attempts' }))
  expect(screen.getByRole('button', { name: 'Attempts' })).toHaveAttribute('aria-pressed', 'true')
})

it('keeps Corrections accessible when a month contains only immutable history dates', async () => {
  auth.user = { user_id: 1, is_admin: true }
  vi.mocked(getCodeAttemptsResult).mockResolvedValue({
    items: [{ ...attempts[0], dive_datetime: '2026-04-10T00:00:00', history_occurred_at: '2026-01-10T00:00:00' }],
    capped: false,
  })
  renderPage('/dives/analysis/5122D?month=2026-01')
  expect(await screen.findByRole('button', { name: 'Show all' })).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Before / after' }))
  expect(screen.getByText('1 rated dive on the chart · score 4.5')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Show all' })).not.toBeInTheDocument()
})

it('summarises every attempt of the code and highlights the dive it came from', async () => {
  renderPage('/dives/analysis/5122D?attempt=6')
  expect(await screen.findByRole('heading', { name: '5122D' })).toBeInTheDocument()
  expect(getCodeAttemptsResult).toHaveBeenCalledWith('5122D', 'self', null, null)
  expect(screen.getByText(/12 graded attempts/)).toBeInTheDocument()
  const focus = screen.getByText(/This dive/).closest('button')!
  expect(within(focus).getByText('10.0')).toBeInTheDocument()
  expect(within(focus).getByText('#1 of 12')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: /Best/ })).toBeInTheDocument()
})

it('a capped diver view omits the cross-population denominator', async () => {
  // In diver view the summaries' attempt_count covers the whole scope, not
  // the selected diver: the capped notice must NOT claim "N of 12" — it
  // uses the count-free wording instead.
  vi.mocked(getCodeAttemptsResult).mockResolvedValue({
    items: attempts.slice(0, 4) as never,
    capped: true,
  })
  renderPage('/dives/analysis/5122D?diver=9')
  expect(await screen.findByRole('heading', { name: '5122D' })).toBeInTheDocument()
  expect(screen.queryByText(/\d+ attempts shown \(of /)).not.toBeInTheDocument()
  expect(screen.getByText('History capped to the newest attempts window for this view.')).toBeInTheDocument()
})

it('a capped all-divers view stays count-free until the matching summary arrives', async () => {
  // While the per-code summary is pending (here it answers OTHER codes
  // only) the bounded items slice must never pose as the history total:
  // count-free capped notice, no falsified denominator (finding 2f038074:
  // the old items.length fallback claimed "of 80" for a period slice).
  vi.mocked(getCodeAttemptsResult).mockResolvedValue({ items: attempts.slice(0, 6) as never, capped: true })
  vi.mocked(getCodeSummaries).mockResolvedValue({ generated_at: day(0), codes: [{ dive_code: 'OTHER99', attempt_count: 1200 } as never], activity: {} } as never)
  renderPage('/dives/analysis/5122D')
  expect(await screen.findByRole('heading', { name: '5122D' })).toBeInTheDocument()
  expect(screen.queryByText(/attempts shown \(of \d+/)).not.toBeInTheDocument()
  // The count-free wording carries the cap (sample tooltip), never a slice
  // posing as the total.
  expect(screen.getByTitle('History capped to the newest attempts window for this view.')).toBeInTheDocument()
})

it('an item-empty period with a missing summary shows no falsified denominator either', async () => {
  // The empty-period case had the old fallback claim "of 0" while the code
  // holds more than 1,000 attempts: unknown until the summary matches.
  vi.mocked(getCodeAttemptsResult).mockResolvedValue({ items: attempts.slice(0, 6) as never, capped: true })
  vi.mocked(getCodeSummaries).mockResolvedValue({ generated_at: day(0), codes: [], activity: {} } as never)
  renderPage('/dives/analysis/5122D?month=1999-01')
  expect(await screen.findByRole('heading', { name: '5122D' })).toBeInTheDocument()
  expect(screen.queryByText(/attempts shown \(of \d+/)).not.toBeInTheDocument()
  expect(screen.getByText('History capped to the newest attempts window for this view.')).toBeInTheDocument()
})

it('the denominator appears only once the per-code summary resolves, not before', async () => {
  // A held-pending summary asks for the count-free notice; when THIS
  // code's summary lands, the real total takes its place — no believable
  // "of slice" while pending, no "of 0" on an empty period.
  vi.mocked(getCodeAttemptsResult).mockResolvedValue({ items: attempts.slice(0, 6) as never, capped: true })
  let release!: (value?: unknown) => void
  vi.mocked(getCodeSummaries).mockImplementation(() => new Promise(resolve => { release = resolve }) as never)
  renderPage('/dives/analysis/5122D')
  await waitFor(() => expect(screen.getByTitle('History capped to the newest attempts window for this view.')).toBeInTheDocument())
  expect(screen.queryByText(/attempts shown \(of \d+/)).not.toBeInTheDocument()
  // THIS code's summary lands: the real denominator switches in.
  release!({ generated_at: day(0), codes: [{ dive_code: '5122D', attempt_count: 1200 } as never], activity: {} } as never)
  expect(await screen.findByText(/6 attempts shown \(of 1200/)).toBeInTheDocument()
})
it('a capped all-divers view takes the real denominator once the matching summary lands', async () => {
  vi.mocked(getCodeAttemptsResult).mockResolvedValue({ items: attempts.slice(0, 6) as never, capped: true })
  vi.mocked(getCodeSummaries).mockResolvedValue({ generated_at: day(0), codes: [{ dive_code: '5122D', attempt_count: 1200 } as never], activity: {} } as never)
  renderPage('/dives/analysis/5122D')
  expect(await screen.findByText(/6 attempts shown \(of 1200/)).toBeInTheDocument()
  expect(screen.queryByText('History capped to the newest attempts window for this view.')).not.toBeInTheDocument()
})

it('opens the viewer over the page and its Analysis action returns to the chart on that dive', async () => {
  renderPage('/dives/analysis/5122D')
  await userEvent.click(await screen.findByRole('button', { name: /Latest/ }))
  expect(await screen.findByRole('dialog')).toHaveTextContent('Viewer 12')
  expect(screen.getByTestId('location')).toHaveTextContent('clip=12')
  await userEvent.click(screen.getByRole('button', { name: 'Analysis' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(screen.getByTestId('location')).toHaveTextContent('sel=12')
})

it('height filters narrow the whole page and keep the scroll position', async () => {
  renderPage('/dives/analysis/5122D')
  await screen.findByRole('heading', { name: '5122D' })
  const scrollTo = vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined)
  await userEvent.click(screen.getAllByRole('button', { name: /^1m/ })[0])
  expect(screen.getByTestId('location')).toHaveTextContent('h=1m')
  expect(screen.getByText(/11 graded attempts/)).toBeInTheDocument()
  expect(scrollTo).not.toHaveBeenCalled()
})

it('keeps an ungraded dive in counts but out of every score view', async () => {
  vi.mocked(getCodeAttemptsResult).mockResolvedValue({ items: [
    ...attempts,
    { id: 13, dive_code: '5122D', performance: '', performance_numeric: 0, height: '1m', dive_datetime: day(1), session_id: 7, is_lineup: false, is_sync: false, platform_type: 'springboard', position: 'D', official_dd: 1.9, video_uuid: 'uuid-13' },
  ] as never, capped: false })
  renderPage('/dives/analysis/5122D')
  expect(await screen.findByRole('heading', { name: '5122D' })).toBeInTheDocument()
  // Sessions still count every attempt; scores cover only the twelve graded ones.
  expect(screen.getByText(/12 graded attempts/)).toBeInTheDocument()
  expect(screen.getByText(/12 graded attempts/).closest('p')).toHaveTextContent('personal median 4.5')
  expect(screen.getByRole('button', { name: 'Show all 7 sessions' })).toBeInTheDocument()
  // The newest dive is ungraded, so the Latest representative falls back to
  // the newest graded dive (id 12, an M) instead of showing a 0.0 score.
  const latestRep = screen.getByRole('button', { name: /Latest/ })
  expect(within(latestRep).getByText('4.5')).toBeInTheDocument()
  expect(within(latestRep).queryByText('0.0')).toBeNull()
})


it('updates chart axis numbers and month labels when the app language changes', async () => {
  const width = vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(600)
  vi.mocked(getCodeAttemptsResult).mockResolvedValue({ items:[{ ...attempts[0], dive_datetime:'2026-02-07T10:00:00' }] as never, capped:false })
  try {
    const { container } = renderPage('/dives/analysis/5122D')
    await screen.findByRole('heading', { name:'5122D' })
    await waitFor(() => expect(container.querySelector('.ca-chart svg')).toBeInTheDocument())
    const labels = () => [...container.querySelectorAll('.ca-chart .ca-axis')].map(e => e.textContent)
    expect(labels()).toContain('2.5')
    expect(labels()).toContain('Feb 26')
    await act(async () => { await i18n.changeLanguage('fr') })
    expect(labels()).toContain('2,5')
    expect(labels()).toContain('févr 26')
    expect(labels()).not.toContain('Feb 26')
  } finally { width.mockRestore(); await act(async () => { await i18n.changeLanguage('en') }) }
})

it('keeps the complete Scores panel when a technique period becomes active', async () => {
  auth.user = { user_id: 1, display_name: 'Test diver', is_admin: true, divers: [] }
  renderPage('/dives/analysis/5122D')
  await screen.findByRole('heading', { name: '5122D' })
  expect(screen.getByRole('heading', { name: 'Scores' })).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Record test technique' }))
  expect(screen.getByRole('heading', { name: 'Scores' })).toBeInTheDocument()
  expect(screen.getByRole('group', { name: 'Chart view' })).toBeInTheDocument()
})

it('opens a busy code on its last three months and a rare one on its whole history', async () => {
  const busy = Array.from({ length: 40 }, (_, index) => ({ ...attempts[index % 12], id: 100 + index, dive_datetime: day(40 - index), session_id: 100 + index }))
  vi.mocked(getCodeAttemptsResult).mockResolvedValue({ items: busy as never, capped: false })
  renderPage('/dives/analysis/5122D')
  await screen.findByRole('heading', { name: '5122D' })
  expect(screen.getByRole('button', { name: '3 months' })).toHaveAttribute('aria-pressed', 'true')
  // Choosing the default again keeps the URL clean; another period is written explicitly.
  await userEvent.click(screen.getByRole('button', { name: 'All' }))
  expect(screen.getByTestId('location')).toHaveTextContent('period=all')
})

it('keeps strangers’ public dives out of the scores in the all-divers scope', async () => {
  auth.user = { user_id: 1, display_name: 'Test diver', is_admin: false, divers: [{ diver_id: 1, access_kind: 'OWNER' }] }
  vi.mocked(getCodeAttemptsResult).mockResolvedValue({ items: [
    ...attempts.map(item => ({ ...item, diver_id: 1 })),
    { ...attempts[0], id: 99, diver_id: 2, performance: 'P', dive_datetime: day(1), session_id: 99 },
  ] as never, capped: false })
  renderPage('/dives/analysis/5122D')
  await screen.findByRole('heading', { name: '5122D' })
  expect(screen.getByText(/personal median/).closest('p')).toHaveTextContent('12 graded attempts')
})

it('shows an ungraded session clip as a neutral dash, not a failed 0', async () => {
  vi.mocked(getCodeAttemptsResult).mockResolvedValue({ items: [
    ...attempts,
    { ...attempts[0], id: 13, performance: '', dive_datetime: day(1), session_id: 7 },
  ] as never, capped: false })
  const { container } = renderPage('/dives/analysis/5122D')
  await screen.findByRole('heading', { name: '5122D' })
  const chip = container.querySelector('[data-attempt-id="13"]')!
  expect(chip).toHaveTextContent('—')
  expect(chip).toHaveClass('is-ungraded')
})

it('opening an older clip widens the default period so the page still describes it', async () => {
  const busy = Array.from({ length: 40 }, (_, index) => ({ ...attempts[index % 12], id: 100 + index, dive_datetime: day(40 - index), session_id: 100 + index }))
  const old = { ...attempts[0], id: 500, performance: 'P', dive_datetime: day(200), session_id: 500 }
  vi.mocked(getCodeAttemptsResult).mockResolvedValue({ items: [old, ...busy] as never, capped: false })
  renderPage('/dives/analysis/5122D?attempt=500')
  await screen.findByRole('heading', { name: '5122D' })
  expect(screen.getByRole('button', { name: '1 year' })).toHaveAttribute('aria-pressed', 'true')
  expect(within(screen.getByText(/This dive/).closest('button')!).getByText('#1 of 41')).toBeInTheDocument()
})

it('a month link shows the whole month even when the adaptive default is shorter', async () => {
  // A heatmap month link arrives without a period: the adaptive 3-month
  // default must not intersect the month filter and empty the view (R95).
  const oldMonth = (() => { const d = new Date(); d.setMonth(d.getMonth() - 6); return d.toISOString().slice(0, 7) })()
  const busy = Array.from({ length: 40 }, (_, index) => ({ ...attempts[index % 12], id: 100 + index, dive_datetime: day(40 - index), session_id: 100 + index }))
  const old = Array.from({ length: 5 }, (_, index) => ({ ...attempts[index], id: 200 + index, dive_datetime: `${oldMonth}-0${index + 1}T10:00:00`, session_id: 200 + index }))
  vi.mocked(getCodeAttemptsResult).mockResolvedValue({ items: [...old, ...busy] as never, capped: false })
  renderPage(`/dives/analysis/5122D?month=${oldMonth}`)
  await screen.findByRole('heading', { name: '5122D' })
  expect(screen.getByText(/5 graded attempts/)).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Show all' })).not.toBeInTheDocument()
})

it('hides the hero trend when the capped window truncates its baseline', async () => {
  // The 20-week baseline needs the full run-up: a capped newest-window
  // covering only the recent weeks must not compare it with a partial past (R96).
  const recent = Array.from({ length: 20 }, (_, index) => ({ ...attempts[index % 12], id: 300 + index, height: '1m', dive_datetime: day(100 - index * 5), session_id: 300 + index }))
  vi.mocked(getCodeAttemptsResult).mockResolvedValue({ items: recent as never, capped: true })
  renderPage('/dives/analysis/5122D')
  await screen.findByRole('heading', { name: '5122D' })
  expect(screen.queryByTitle('Median of the last 6 weeks compared with the 20 weeks before.')).not.toBeInTheDocument()
})

it('shows the hero trend for the same window when it is not capped', async () => {
  const recent = Array.from({ length: 20 }, (_, index) => ({ ...attempts[index % 12], id: 300 + index, height: '1m', dive_datetime: day(100 - index * 5), session_id: 300 + index }))
  vi.mocked(getCodeAttemptsResult).mockResolvedValue({ items: recent as never, capped: false })
  renderPage('/dives/analysis/5122D')
  await screen.findByRole('heading', { name: '5122D' })
  expect(screen.getByTitle('Median of the last 6 weeks compared with the 20 weeks before.')).toBeInTheDocument()
})

it('Back returns to the page that opened the analysis, and a deep link falls back to the Library', async () => {
  window.history.replaceState({ usr: null, key: 'profile', idx: 0 }, '', '/users/7')
  window.history.pushState({ usr: { returnTo: '/dives?view=codes' }, key: 'analysis', idx: 1 }, '', '/dives/analysis/5122D')
  const view = render(<BrowserRouter><Routes>
    <Route path="/dives/analysis/:diveCode" element={<CodeAnalysis />} />
    <Route path="/users/:id" element={<div>Profile</div>} />
  </Routes></BrowserRouter>)
  await screen.findByRole('heading', { name: '5122D' })
  await userEvent.click(screen.getByRole('button', { name: 'Back' }))
  expect(await screen.findByText('Profile')).toBeInTheDocument()
  view.unmount()

  window.history.replaceState({ usr: null, key: 'deep', idx: 0 }, '', '/dives/analysis/5122D')
  render(<BrowserRouter><Routes>
    <Route path="/dives/analysis/:diveCode" element={<CodeAnalysis />} />
    <Route path="/dives" element={<div>Library</div>} />
  </Routes></BrowserRouter>)
  await screen.findByRole('heading', { name: '5122D' })
  await userEvent.click(screen.getByRole('button', { name: 'Back to Library' }))
  expect(await screen.findByText('Library')).toBeInTheDocument()
  window.history.replaceState(null, '', '/')
})
