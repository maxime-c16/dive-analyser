import {render,screen,waitFor} from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import {BrowserRouter} from 'react-router-dom'
import {beforeEach,it,expect,vi} from 'vitest'
import Dives from './Dives'
import {api} from '../services/api'
vi.mock('../contexts/AuthContext',()=>({useAuth:()=>({user:{user_id:5,role:'friend',divers:[],features:{shared_sessions:true}}}),isFriend:()=>true}))
vi.mock('../services/api',()=>({api:{get:vi.fn()}}))
vi.mock('../services/mediaApi',()=>({getMediaStatus:vi.fn().mockResolvedValue({poster_url:null,playback_url:null})}))
beforeEach(()=>{window.history.replaceState(null,'','/dives?scope=all');vi.stubGlobal('IntersectionObserver',class{observe(){}disconnect(){}})
vi.mocked(api.get).mockImplementation(async(url)=>({data:url==='/api/v1/shared-sessions'?{items:[{session_id:9,date:'2026-10-17',videos:[],video_count:2,total_duration:3600,total_bytes:10}],next_cursor:null}:url==='/api/v1/divers'?[]:[{id:1,dive_code:'103B',height:'1m',dive_datetime:'2026-10-17T10:00:00',performance:'G',performance_numeric:3,platform_type:'springboard'}]}))})
it('keeps session cards in the normal feed for legacy filter URLs (the content-type select owns `content`, not `kind`)',async()=>{
 window.history.replaceState(null,'','/dives?scope=all&kind=sessions')
 render(<BrowserRouter><Dives/></BrowserRouter>)
 expect(await screen.findByRole('link',{name:'Training session · 2 videos'})).toBeInTheDocument()
 expect(await screen.findByRole('button',{name:/Open 103B attempt/})).toBeInTheDocument()
 expect(screen.queryByRole('button',{name:'Sessions'})).toBeNull()
})
it('renders sessions in list view too',async()=>{
 window.history.replaceState(null,'','/dives?scope=all&view=list')
 render(<BrowserRouter><Dives/></BrowserRouter>)
 const link=await screen.findByRole('link',{name:'Training session · 2 videos'})
 const attempt=await screen.findByRole('button',{name:/Open 103B attempt/})
 expect(link.compareDocumentPosition(attempt) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
})
it('hides full recordings while a text search is active, in both views',async()=>{
 for(const view of ['','&view=list']){
  window.history.replaceState(null,'',`/dives?scope=all&q=103B${view}`)
  const page=render(<BrowserRouter><Dives/></BrowserRouter>)
  expect(await screen.findByRole('button',{name:/Open 103B attempt/})).toBeInTheDocument()
  expect(screen.queryByRole('link',{name:'Training session · 2 videos'})).toBeNull()
  page.unmount()
 }
})
it('hides full recordings when a dive-specific filter is active',async()=>{
 // A matching dive stays visible while its session card goes away.
 window.history.replaceState(null,'','/dives?scope=all&performance=G')
 render(<BrowserRouter><Dives/></BrowserRouter>)
 expect(await screen.findByRole('button',{name:/Open 103B attempt/})).toBeInTheDocument()
 expect(screen.queryByRole('link',{name:'Training session · 2 videos'})).toBeNull()
})
it('shows a consistent empty state when filters hide both sessions and dives',async()=>{
 window.history.replaceState(null,'','/dives?scope=all&height=10m')
 render(<BrowserRouter><Dives/></BrowserRouter>)
 // NB: the loader also carries role="status", so wait for the empty-state
 // copy itself (the spinner unmounts and would fail a node-identity check).
 expect(await screen.findByText('No attempts match this search.',{},{timeout:5000})).toBeInTheDocument()
 expect(screen.queryByRole('link',{name:'Training session · 2 videos'})).toBeNull()
 expect(screen.queryByRole('button',{name:/Open .* attempt/})).toBeNull()
})
it('applies the period window to sessions in both views',async()=>{
 const today=new Date().toISOString().slice(0,10)
 const old=new Date(Date.now()-400*86400000).toISOString().slice(0,10)
 vi.mocked(api.get).mockImplementation(async(url)=>({data:url==='/api/v1/shared-sessions'
  ?{items:[
   {session_id:11,date:today,videos:[],video_count:2,total_duration:3600,total_bytes:10},
   {session_id:12,date:old,videos:[],video_count:3,total_duration:3600,total_bytes:10},
  ],next_cursor:null}
  :url==='/api/v1/divers'?[]:[{id:1,dive_code:'103B',height:'1m',dive_datetime:`${today}T10:00:00`,performance:'G',performance_numeric:3,platform_type:'springboard'}]}))
 for(const view of ['','&view=list']){
  window.history.replaceState(null,'',`/dives?scope=all&period=30d${view}`)
  const page=render(<BrowserRouter><Dives/></BrowserRouter>)
  expect(await screen.findByRole('link',{name:'Training session · 2 videos'})).toBeInTheDocument()
  expect(screen.queryByRole('link',{name:'Training session · 3 videos'})).toBeNull()
  page.unmount()
 }
})
it('content type defaults to the full feed and selecting "Sessions" hides the dives, persisting in the URL',async()=>{
 render(<BrowserRouter><Dives/></BrowserRouter>)
 expect(await screen.findByRole('link',{name:'Training session · 2 videos'})).toBeInTheDocument()
 expect(await screen.findByRole('button',{name:/Open 103B attempt/})).toBeInTheDocument()
 const type=screen.getByRole('combobox',{name:'Content type'})
 expect(type).toHaveValue('')
 await userEvent.selectOptions(type,'sessions')
 expect(screen.queryByRole('button',{name:/Open .* attempt/})).toBeNull()
 expect(screen.getByRole('link',{name:'Training session · 2 videos'})).toBeInTheDocument()
 expect(window.location.search).toContain('content=sessions')
})
it('content=dives hides the session bundles and reset restores the full feed',async()=>{
 window.history.replaceState(null,'','/dives?scope=all&content=dives')
 render(<BrowserRouter><Dives/></BrowserRouter>)
 expect(await screen.findByRole('button',{name:/Open 103B attempt/})).toBeInTheDocument()
 expect(screen.queryByRole('link',{name:'Training session · 2 videos'})).toBeNull()
 await userEvent.click(screen.getByRole('button',{name:'Reset filters'}))
 expect(await screen.findByRole('link',{name:'Training session · 2 videos'})).toBeInTheDocument()
 expect(window.location.search).not.toContain('content=')
})
it('clears the content filter when entering the aggregated views', { timeout: 20_000 }, async () => {
  // The review finding: a parked Séances select above dive summaries is a
  // contradiction. Entering Codes clears the content param — the select
  // stands down and the filter state matches the displayed results.
  window.history.replaceState(null, '', '/dives?scope=all&content=sessions&view=codes')
  vi.mocked(api.get).mockImplementation(async (url) => {
    if (url === '/api/v1/dives/library/codes') {
      return Promise.resolve({ data: { generated_at: '2026-10-17T10:00:00', codes: [{ dive_code: '103B', analytics: true, attempt_count: 1, scored_count: 1, session_count: 1, average: 3, median: 3, best: 3, success_rate: 100, first_attempt_at: '2026-10-17T10:00:00', last_attempt_at: '2026-10-17T10:00:00', heights: ['1m'], ratings: { G: 1 }, trend: null, spark: [3], months: {}, latest: { id: 1, dive_code: '103B', dive_datetime: '2026-10-17T10:00:00', video_uuid: 'uuid-1' }, recent: [] }], activity: { current: { attempt_count: 1, session_count: 1, code_count: 1, median: 3 }, previous: { attempt_count: 0, session_count: 0, code_count: 0, median: null }, months: [], weeks: [] } } })
    }
    if (url === '/api/v1/shared-sessions') return { data: { items: [{ session_id: 9, date: '2026-10-17', videos: [], video_count: 2, total_duration: 3600, total_bytes: 10 }], next_cursor: null } }
    if (url === '/api/v1/divers') return { data: [] }
    return { data: [{ id: 1, dive_code: '103B', height: '1m', dive_datetime: '2026-10-17T10:00:00', performance: 'G', performance_numeric: 3, platform_type: 'springboard' }] }
  })
  render(<BrowserRouter><Dives /></BrowserRouter>)
  const select = await screen.findByRole('combobox', { name: 'Content type' }, { timeout: 10000 })
  // The param was cleared on entering the aggregated view: the select stands
  // down on the neutral value while the dive summaries render.
  expect(select).toHaveValue('')
  expect((await screen.findAllByText('103B', {}, { timeout: 10000 })).length).toBeGreaterThan(0)
  expect(window.location.search).not.toContain('content=')
})
it('re-arms the content filter on the feed views', async () => {
  window.history.replaceState(null, '', '/dives?scope=all&content=sessions')
  render(<BrowserRouter><Dives /></BrowserRouter>)
  const select = await screen.findByRole('combobox', { name: 'Content type' }, { timeout: 10000 })
  expect(select).toBeEnabled()
  expect(await screen.findByRole('link', { name: 'Training session · 2 videos' }, { timeout: 10000 })).toBeInTheDocument()
  await waitFor(() => expect(screen.queryByRole('button', { name: /Open .* attempt/ })).toBeNull())
})
it('content=sessions drops the dive pager and says when every session is loaded',async()=>{
 // Dive pages never show in the sessions-only feed: their "Load more dives"
 // button was a dead click there, with no sign that the list had ended.
 vi.mocked(api.get).mockImplementation(async(url)=>({data:url==='/api/v1/shared-sessions'
  ?{items:[{session_id:9,date:'2026-10-17',videos:[],video_count:2,total_duration:3600,total_bytes:10}],next_cursor:null}
  :url==='/api/v1/divers'?[]:{items:[{id:1,dive_code:'103B',height:'1m',dive_datetime:'2026-10-17T10:00:00',performance:'G',performance_numeric:3,platform_type:'springboard'}],next_cursor:'p2'}}))
 window.history.replaceState(null,'','/dives?scope=all&content=sessions')
 render(<BrowserRouter><Dives/></BrowserRouter>)
 expect(await screen.findByRole('link',{name:'Training session · 2 videos'})).toBeInTheDocument()
 expect(await screen.findByText('All sessions are loaded.')).toBeInTheDocument()
 expect(screen.queryByRole('button',{name:'Load more dives'})).toBeNull()
})
it('says everything is loaded once neither pager has anything left',async()=>{
 render(<BrowserRouter><Dives/></BrowserRouter>)
 expect(await screen.findByRole('button',{name:/Open 103B attempt/})).toBeInTheDocument()
 expect(await screen.findByText('Everything is loaded.')).toBeInTheDocument()
})
it('does not claim the end while the sessions read is pending or has failed',async()=>{
 for(const sessions of [()=>new Promise(()=>{}),()=>Promise.reject(new Error('down'))]){
  vi.mocked(api.get).mockImplementation(async(url)=>url==='/api/v1/shared-sessions'?sessions() as never
   :{data:url==='/api/v1/divers'?[]:{items:[{id:1,dive_code:'103B',height:'1m',dive_datetime:'2026-10-17T10:00:00',performance:'G',performance_numeric:3,platform_type:'springboard'}],next_cursor:null}})
  const page=render(<BrowserRouter><Dives/></BrowserRouter>)
  expect(await screen.findByRole('button',{name:/Open 103B attempt/})).toBeInTheDocument()
  await new Promise(r=>setTimeout(r,50))
  expect(screen.queryByText('Everything is loaded.')).toBeNull()
  page.unmount()
 }
})
