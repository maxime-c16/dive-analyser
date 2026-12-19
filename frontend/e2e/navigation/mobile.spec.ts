import { test, expect, type Page } from '@playwright/test'
const nav = (page: Page) => page.locator('.mobile-tab-bar')
const open = (page:Page, query = '') => page.goto(`/e2e/fixtures/navigation-review.html?${query}`)
const go = (page:Page, path:string) => page.evaluate(path => (window as any).reviewRouter.navigate(path), path)
const offset = (page:Page) => page.evaluate(() => parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--mobile-nav-offset')))
for (const lang of ['fr','en']) for (const width of [320,390,430,767,768,1023,1024,1366,1440]) {
  test(`${lang} ${width}px library layout, active link, offset and last content`, async ({page}) => {
    await page.setViewportSize({width,height:844}); await open(page,`lang=${lang}&long=1`)
    const heading = page.getByRole('heading', { name: lang === 'fr' ? 'Bibliothèque' : 'Library', level: 1 })
    const add = page.getByRole('button', { name: lang === 'fr' ? 'Ajouter des vidéos' : 'Add videos' })
    await expect(heading).toBeVisible()
    await expect(add).toBeVisible()
    const titleBox = (await heading.boundingBox())!
    const addBox = (await add.boundingBox())!
    expect(titleBox.x + titleBox.width).toBeLessThanOrEqual(addBox.x)
    expect(addBox.y + addBox.height / 2).toBeCloseTo(titleBox.y + titleBox.height / 2, 0)
    if (width >= 1024) {
      await expect(nav(page)).toHaveCount(0)
      expect(await offset(page)).toBe(0)
      const layout = await page.evaluate(() => {
        const bounds = (selector: string) => document.querySelector(selector)!.getBoundingClientRect()
        return {
          sidebarDivider: bounds('aside .workspace-heading').bottom,
          libraryDivider: bounds('.library-heading').bottom,
          firstNavItem: bounds('aside nav a').top,
          toolbar: bounds('.library-tools').top,
          overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        }
      })
      expect(layout.libraryDivider).toBeCloseTo(layout.sidebarDivider, 0)
      expect(layout.toolbar).toBeCloseTo(layout.firstNavItem, 0)
      expect(layout.overflow).toBe(0)
      return
    }
    await expect(nav(page)).toBeVisible();expect(await offset(page)).toBeGreaterThan(60)
    expect(await page.evaluate(()=>document.documentElement.scrollWidth-document.documentElement.clientWidth)).toBe(0)
    await expect(nav(page).getByRole('link')).toHaveCount(5)
    await expect(nav(page).getByRole('link',{name:lang==='fr'?'Bibliothèque':'Library'})).toHaveAttribute('aria-current','page')
    const geometry = await nav(page).locator('a').evaluateAll(links => links.map(link => { const r=link.getBoundingClientRect();const label=link.querySelector('span')!.getBoundingClientRect();return {width:r.width,height:r.height,contained:label.left>=r.left&&label.right<=r.right,visible:getComputedStyle(link.querySelector('span')!).display!=='none'} }))
    for(const item of geometry){expect(item.width).toBeGreaterThanOrEqual(48);expect(item.height).toBeGreaterThanOrEqual(48);expect(item.contained).toBe(true);expect(item.visible).toBe(true)}
    await page.evaluate(()=>window.scrollTo(0,document.documentElement.scrollHeight));await page.waitForTimeout(50)
    const last=page.getByRole('button',{name:/Open 103B attempt|Ouvrir.*103B/}).last()
    await expect(last).toBeVisible()
    expect(await last.evaluate(el => {const r=el.getBoundingClientRect();return el.contains(document.elementFromPoint(r.x+r.width/2,r.bottom-4))})).toBe(true)
    expect(await last.evaluate(el=>el.getBoundingClientRect().bottom)).toBeLessThan(await nav(page).evaluate(el=>el.getBoundingClientRect().top))
  })
}
test('avatar roles, nested history, inert, focus and offset',async({page})=>{
  await page.setViewportSize({width:390,height:844});await open(page,'lang=en')
  const trigger=page.getByRole('button',{name:'Account navigation'})
  await trigger.click();await expect(nav(page)).toHaveCount(0);expect(await offset(page)).toBe(0)
  const sheet=page.getByRole('dialog',{name:'Account navigation'})
  await expect(sheet.getByRole('link',{name:'My profile'})).toBeVisible()
  await expect(sheet.getByRole('button',{name:'Review'})).toHaveAttribute('aria-expanded','false')
  await expect(sheet.getByRole('button',{name:'Operations'})).toHaveAttribute('aria-expanded','false')
  expect(await page.locator('#main-content').evaluate(el=>!!el.closest('[inert]'))).toBe(true)
  await sheet.getByRole('button',{name:"What's new"}).click();await expect(page.getByRole('dialog')).toHaveCount(2)
  await page.keyboard.press('Escape');await expect(sheet).toBeVisible();await expect(nav(page)).toHaveCount(0)
  await page.keyboard.press('Escape');await expect(trigger).toBeFocused();await expect(nav(page)).toBeVisible()
  await open(page,'role=diver');await trigger.click();await expect(page.getByRole('button',{name:'Review'})).toHaveCount(0);await expect(page.getByRole('button',{name:'Operations'})).toHaveCount(0)
})
test('phone conversation replaces pills; draft survives notifications and send clears it',async({page})=>{
  await page.setViewportSize({width:390,height:844});await open(page,'path=/messages/1')
  await expect(page.getByRole('textbox',{name:'Your message'})).toBeVisible();await expect(nav(page)).toHaveCount(0);expect(await offset(page)).toBe(0)
  const input=page.getByRole('textbox',{name:'Your message'});await input.fill('A persistent local draft')
  const send=page.getByRole('button',{name:'Send',exact:true})
  expect(await send.evaluate(el=>el.getBoundingClientRect().bottom)).toBeLessThanOrEqual(844)
  await page.getByTestId('notifications-button').filter({visible:true}).click();await expect(nav(page)).toBeVisible()
  await nav(page).getByRole('link',{name:'Messages'}).click();await expect(input).toHaveValue('A persistent local draft')
  await send.click();await expect(input).toHaveValue('')
  expect(await page.evaluate(()=>sessionStorage.getItem('message-draft:v1:900001:1'))).toBeNull()
  await page.getByRole('link',{name:'← Messages'}).click();await expect(nav(page)).toBeVisible()
})
test('tablet keeps pills, profile mapping and evaluation tab URL survives navigation and Back',async({page})=>{
  await page.setViewportSize({width:820,height:1024});await open(page,'path=/messages/1');await expect(nav(page)).toBeVisible()
  await go(page,'/users/900002');await expect(nav(page).getByRole('link',{name:'Community'})).toHaveAttribute('aria-current','page')
  await nav(page).getByRole('link',{name:'Evaluations'}).click();await page.getByRole('tab',{name:'History',exact:true}).click()
  await nav(page).getByRole('link',{name:'Library'}).click();await nav(page).getByRole('link',{name:'Evaluations'}).click()
  expect(await page.evaluate(()=>(window as any).reviewRouter.state.location.search)).toContain('tab=history')
  await page.evaluate(()=>(window as any).reviewRouter.navigate(-1));await expect(page.getByRole('heading',{name:'Library',level:1})).toBeVisible()
})
test('viewer, upload and jury hide pills and restore on exit; the admin identity sheet stays on screen',async({page})=>{
  await page.setViewportSize({width:390,height:844});await open(page)
  await page.getByRole('button',{name:'Open 103B attempt'}).first().click();await expect(nav(page)).toHaveCount(0);expect(await offset(page)).toBe(0)
  // The clip URL hides navigation before the lazy viewer has mounted.
  // Wait for its actual overlay/focus registration before testing Escape.
  await expect(page.getByRole('dialog',{name:/Local reviewer 103B/})).toBeFocused()
  await page.keyboard.press('Escape');await expect(nav(page)).toBeVisible()
  await page.locator('input[type=file]').setInputFiles({name:'local.mp4',mimeType:'video/mp4',buffer:Buffer.from('local fixture video')});page.once('dialog',dialog=>dialog.accept());await expect(nav(page)).toHaveCount(0);await page.keyboard.press('Escape');await expect(nav(page)).toBeVisible()
  await go(page,'/evaluations')
  await page.getByRole('tab', {name:'Judge', exact:true}).click()
  await page.getByRole('button',{name:/^Judge \d+ more$/}).click();await expect(page.locator('.eval-stage-root')).toBeVisible();await expect(nav(page)).toHaveCount(0);await page.keyboard.press('Escape');await expect(nav(page)).toBeVisible();
  // Name and email are edited in a sheet: its actions sit above the pills, inside the screen.
  await go(page,'/admin/users/900002?section=profile');await page.getByRole('button',{name:'Edit',exact:true}).click()
  const sheet=page.getByRole('dialog',{name:'Name and email'});await sheet.getByRole('textbox',{name:'Display name',exact:true}).fill('Edited fixture')
  // The sheet rises into place first.
  await expect.poll(()=>sheet.getByRole('button',{name:'Save changes'}).evaluate(el=>el.getBoundingClientRect().bottom)).toBeLessThanOrEqual(844)
  await sheet.getByRole('button',{name:'Cancel'}).click();await expect(sheet).toHaveCount(0);await expect(nav(page)).toBeVisible()
})
test('remembers URL and scroll, retap scrolls without route reset, never reopens a clip',async({page})=>{
  await page.setViewportSize({width:390,height:844});await open(page,'long=1')
  await page.getByRole('textbox',{name:'Search dives'}).fill('103');await page.evaluate(()=>(document.activeElement as HTMLElement).blur());await expect(nav(page)).toBeVisible();await page.waitForTimeout(400)
  await page.evaluate(()=>window.scrollTo(0,700));await page.waitForTimeout(50)
  await nav(page).getByRole('link',{name:'Community'}).click();await nav(page).getByRole('link',{name:'Library'}).click()
  await expect(page.getByRole('textbox',{name:'Search dives'})).toHaveValue('103')
  await expect.poll(()=>page.evaluate(()=>window.scrollY)).toBeGreaterThan(600)
  await nav(page).getByRole('link',{name:'Library'}).click();await expect.poll(()=>page.evaluate(()=>window.scrollY)).toBe(0)
  expect(await page.evaluate(()=>(window as any).reviewRouter.state.location.search)).not.toContain('clip=')
})
test('landscape and enlarged text remain usable',async({page})=>{
  await page.setViewportSize({width:844,height:390});await open(page,'lang=fr')
  await page.evaluate(()=>document.documentElement.style.fontSize='24px');await expect(nav(page)).toBeVisible()
  for(const link of await nav(page).getByRole('link').all()) { await expect(link).toBeVisible();expect(await link.evaluate(el=>el.scrollWidth<=el.clientWidth)).toBe(true) }
  await expect.poll(()=>offset(page)).toBeGreaterThan(60)
})
test('upload in flight keeps navigation hidden and Escape cannot interrupt it',async({page})=>{
  await page.setViewportSize({width:390,height:844});await open(page,'holdUpload=1')
  await page.locator('input[type=file]').setInputFiles({name:'local.mp4',mimeType:'video/mp4',buffer:Buffer.from('local fixture')})
  await page.getByPlaceholder('103B',{exact:true}).fill('103B');await page.getByRole('button',{name:'Save and finish'}).click()
  await expect(page.getByRole('button',{name:'Adding…'})).toBeDisabled();await page.keyboard.press('Escape');await expect(nav(page)).toHaveCount(0)
  await page.evaluate(()=>(window as any).finishReviewUpload());await expect(nav(page)).toBeVisible()
})
test('viewer comments and mentions consume Escape before closing the reader',async({page})=>{
  await page.setViewportSize({width:390,height:844});await open(page)
  await page.getByRole('button',{name:'Open 103B attempt'}).first().click()
  await page.getByRole('button',{name:'Comments',exact:true}).click()
  await page.locator('.clip-panel-comments textarea').fill('@Fan')
  const option=page.getByRole('option',{name:'Fixture Fanny @fanny'});await expect(option).toBeVisible()
  expect(await option.evaluate(el=>{const r=el.getBoundingClientRect();return el.contains(document.elementFromPoint(r.left+10,r.top+10))})).toBe(true)
  await page.keyboard.press('Escape');await expect(option).toHaveCount(0);await expect(nav(page)).toHaveCount(0)
  await page.keyboard.press('Escape');await expect(page.locator('.clip-viewer')).toBeVisible()
  await page.keyboard.press('Escape');await expect(nav(page)).toBeVisible()
})
test('global sync notices reserve their height',async({page})=>{
  await page.setViewportSize({width:390,height:844});await open(page,'long=1')
  await page.evaluate(()=>(window as any).showReviewSyncError());await expect(page.getByText('Local sync error').first()).toBeVisible()
  const rects=await page.locator('.mobile-bottom-notice').evaluateAll(els=>els.filter(e=>e.getBoundingClientRect().height>0).map(e=>e.getBoundingClientRect().toJSON()).sort((a,b)=>a.top-b.top))
  for(let i=1;i<rects.length;i++)expect(rects[i-1].bottom).toBeLessThanOrEqual(rects[i].top)
})
test('sidebar brand is a link back to the library',async({page})=>{
  await page.setViewportSize({width:1280,height:844});await open(page,'lang=fr&long=1')
  await go(page,'/messages')
  const brand=page.locator('aside .workspace-heading a')
  await brand.click()
  await expect(page.getByRole('heading',{name:'Bibliothèque',level:1})).toBeVisible()
  expect(await page.evaluate(()=>(window as any).reviewRouter.state.location.pathname)).toBe('/dives')
})
test('touch editing policy and viewport shrink restore navigation after blur',async({page})=>{
  await page.setViewportSize({width:390,height:844});await open(page)
  const coarse=await page.evaluate(()=>matchMedia('(pointer: coarse)').matches)
  await page.getByRole('textbox',{name:'Search dives'}).focus()
  if(coarse){await expect(nav(page)).toHaveCount(0);expect(await offset(page)).toBe(0)}else await expect(nav(page)).toBeVisible()
  await page.evaluate(()=>(document.activeElement as HTMLElement).blur());await expect(nav(page)).toBeVisible()
})

// Stacked rows (phone) and table columns (desktop) are separate layouts.
for (const width of [390, 1280]) {
  test(`admin rows open the intended account at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 })
    // Phones open Administration on its list of sections; Users is one tap in.
    await open(page, `lang=en&path=${encodeURIComponent('/admin?tab=users')}`)
    const search = page.getByRole('searchbox', { name: 'Search users' })
    await search.fill('Fixture')
    // A row-sized overlay on a table row can cover its siblings in WebKit.
    const first = page.getByRole('button', { name: 'Manage Fixture Fanny' })
    await expect(first).toBeEnabled()
    await first.click()
    await expect(page.getByRole('heading', { name: 'Fixture Fanny' })).toBeVisible()
    await page.getByRole('button', { name: 'Back to users' }).click()
    await expect(search).toHaveValue('Fixture')
    await page.getByText('alex@example.test').click()
    await expect(page.getByRole('heading', { name: 'Fixture Alex' })).toBeVisible()
  })
}
