import { test, expect, request, Locator, Page } from './fixtures'

// P2-U9: the gates that are cheap enough to run on every pass.
//
// The pinned performance protocol lives in `performance.spec.ts` and is
// throttled to minutes; everything here is a yes/no property of the shipped
// build or of the running page, so it belongs in the ordinary suite where a
// regression is caught the day it lands rather than at the next baseline.
//
// Covers P2-U9 scenarios 2, 3, 4 and 5, the two accessibility items U3..U8
// left open, and the response headers step 8 asks for.

const ASSET_PREFIX = '/assets/helixhr/helixhr/assets/'

/** Every route the phone tab bar and More sheet can reach, with the chunk
 * name Vite gives its page component. */
const LAZY_ROUTES = [
  { path: '/helixhr/leave', chunk: 'Leave' },
  { path: '/helixhr/timesheet', chunk: 'Timesheet' },
  { path: '/helixhr/requests', chunk: 'Requests' },
  { path: '/helixhr/attendance', chunk: 'Attendance' },
  { path: '/helixhr/documents', chunk: 'Documents' },
  { path: '/helixhr/notifications', chunk: 'Notifications' },
  { path: '/helixhr/profile', chunk: 'Profile' },
  { path: '/helixhr/payslips', chunk: 'Payslips' },
  { path: '/helixhr/holidays', chunk: 'Holidays' },
  { path: '/helixhr/directory', chunk: 'Directory' },
  // Plan 2026-10-17-001 U1 (EP-24): /team now sends an employee with no
  // reports Home before its chunk loads, so My projects stands in as the
  // route this employee reaches by URL. navigation.spec.ts covers the
  // redirect itself.
  { path: '/helixhr/my-projects', chunk: 'MyProjects' },
]

/** Press Tab until `target` holds focus, so `:focus-visible` is the keyboard's
 * and not a script's. */
async function tabTo(page: Page, target: Locator, presses = 60) {
  for (let press = 0; press < presses; press += 1) {
    await page.keyboard.press('Tab')
    if (await target.evaluate((node) => node === document.activeElement)) return
  }
  throw new Error(`Tab never reached the target in ${presses} presses`)
}

/** The outline the browser actually draws on `target`. */
function ringOf(target: Locator) {
  return target.evaluate((node) => {
    const style = getComputedStyle(node)
    return { style: style.outlineStyle, color: style.outlineColor, width: style.outlineWidth }
  })
}

function scriptUrls(page: Page) {
  const urls: string[] = []
  page.on('request', (request) => {
    if (request.resourceType() === 'script' || request.resourceType() === 'stylesheet') {
      urls.push(new URL(request.url()).pathname)
    }
  })
  return urls
}

test.describe('employee', () => {
  test.beforeEach(async ({}, testInfo) => {
    test.skip(!testInfo.project.name.startsWith('employee'), 'employee-only scenarios')
  })

  // A portrait lock leaves a user whose device is mounted sideways unable to
  // use the installed app, and nothing in the layout needs it.
  test('the web manifest does not lock the orientation', async ({ page }) => {
    const response = await page.request.get('/assets/helixhr/helixhr/manifest.webmanifest')
    expect(response.ok()).toBe(true)
    expect(await response.json()).not.toHaveProperty('orientation')
  })

  test('the viewport opts in to the full screen so safe-area insets resolve', async ({ page }) => {
    await page.goto('/helixhr/')
    await expect(page.locator('meta[name="viewport"]')).toHaveAttribute('content', /viewport-fit=cover/)
  })

  // ── Scenario 2 ────────────────────────────────────────────────────────
  test('every primary route arrives as its own lazy chunk (P2-R21)', async ({ page }) => {
    // Data Saver is on, so the shell's idle warming of the tab chunks stays
    // off and "initial payload" means what it says.
    await page.addInitScript(() => {
      Object.defineProperty(navigator, 'connection', { value: { saveData: true }, configurable: true })
    })
    const requested = scriptUrls(page)

    await page.goto('/helixhr/')
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    await page.waitForLoadState('networkidle')

    const onLoad = [...requested]
    // No page component other than the Dashboard's may be in the initial
    // payload: that is the whole point of the router's dynamic imports.
    for (const route of LAZY_ROUTES) {
      expect(
        onLoad.some((url) => url.startsWith(`${ASSET_PREFIX}${route.chunk}-`)),
        `${route.chunk} was in the initial payload`,
      ).toBe(false)
    }

    for (const route of LAZY_ROUTES) {
      const before = requested.length
      await page.goto(route.path)
      await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
      await page.waitForLoadState('networkidle')
      const fetched = requested.slice(before)
      expect(
        fetched.some((url) => url.startsWith(`${ASSET_PREFIX}${route.chunk}-`)),
        `${route.path} did not fetch a ${route.chunk} chunk: ${fetched.join(', ')}`,
      ).toBe(true)
    }
  })

  test('the tab bar chunks are fetched once the shell is idle, unless Data Saver is on', async ({ page, browser }) => {
    const tabChunks = ['Leave', 'Timesheet', 'Requests']
    const fetched = (urls: string[], chunk: string) =>
      urls.some((url) => url.startsWith(`${ASSET_PREFIX}${chunk}-`))

    const warmed = scriptUrls(page)
    await page.goto('/helixhr/')
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    for (const chunk of tabChunks) {
      await expect
        .poll(() => fetched(warmed, chunk), { message: `${chunk} was not warmed on idle`, timeout: 15_000 })
        .toBe(true)
    }

    const context = await browser.newContext({ storageState: 'tests/.auth/employee.json' })
    await context.addInitScript(() => {
      Object.defineProperty(navigator, 'connection', { value: { saveData: true }, configurable: true })
    })
    const saver = await context.newPage()
    const saved = scriptUrls(saver)
    await saver.goto('/helixhr/')
    await expect(saver.getByRole('heading', { level: 1 })).toBeVisible()
    await saver.waitForLoadState('networkidle')
    await saver.waitForTimeout(7000) // past the shell's 5 s warm delay
    for (const chunk of tabChunks) expect(fetched(saved, chunk), `${chunk} was warmed on Data Saver`).toBe(false)
    await context.close()
  })

  // ── Scenario 3 ────────────────────────────────────────────────────────
  test('a hidden tab stops polling, and returning refreshes the count once', async ({ browser }) => {
    const context = await browser.newContext({ storageState: 'tests/.auth/employee.json' })
    // The page starts hidden, so the poll never starts. Overriding the
    // property is the only way to move `visibilityState` from a test:
    // Playwright can dispatch the event but cannot background a real tab.
    await context.addInitScript(() => {
      let state = 'hidden'
      Object.defineProperty(document, 'visibilityState', { get: () => state, configurable: true })
      Object.defineProperty(document, 'hidden', { get: () => state === 'hidden', configurable: true })
      ;(window as unknown as { __setVisibility: (next: string) => void }).__setVisibility = (next) => {
        state = next
        document.dispatchEvent(new Event('visibilitychange'))
        // Both events, on purpose: a phone returning from the app switcher
        // fires them together and must still cost one request.
        window.dispatchEvent(new Event('focus'))
      }
    })
    const page = await context.newPage()

    const counts: string[] = []
    page.on('request', (request) => {
      if (request.url().includes('frappe.client.get_count')) counts.push(request.url())
    })

    await page.goto('/helixhr/')
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    await page.waitForLoadState('networkidle')

    // The bootstrap already carried the unread number, so a hidden page owes
    // the server nothing at all.
    expect(counts, counts.join('\n')).toEqual([])

    await page.evaluate(() =>
      (window as unknown as { __setVisibility: (next: string) => void }).__setVisibility('visible'),
    )
    await expect.poll(() => counts.length).toBe(1)

    // Going away and coming back is one more, not two, and no timer was
    // left behind by the first return.
    await page.evaluate(() =>
      (window as unknown as { __setVisibility: (next: string) => void }).__setVisibility('hidden'),
    )
    await page.evaluate(() =>
      (window as unknown as { __setVisibility: (next: string) => void }).__setVisibility('visible'),
    )
    await expect.poll(() => counts.length).toBe(2)
    await page.waitForTimeout(2_000)
    expect(counts.length).toBe(2)

    await context.close()
  })

  // ── Scenario 4 ────────────────────────────────────────────────────────
  test('the built assets expose no source map, no unhashed name and no mixed content', async ({
    page,
    request,
  }) => {
    const requested = scriptUrls(page)
    const insecure: string[] = []
    page.on('request', (r) => {
      if (r.url().startsWith('http://') && !r.url().includes('localhost') && !r.url().includes('127.0.0.1')) {
        insecure.push(r.url())
      }
    })

    await page.goto('/helixhr/')
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    await page.waitForLoadState('networkidle')

    expect(insecure, insecure.join('\n')).toEqual([])
    expect(requested.filter((url) => url.endsWith('.map'))).toEqual([])

    const assets = requested.filter((url) => url.startsWith(ASSET_PREFIX))
    expect(assets.length, 'no built assets were served').toBeGreaterThan(0)
    for (const url of assets) {
      // Vite's content hash: `Name-8charhash.js`. An unhashed asset cannot
      // be cached immutably, which is the other half of P2-U9 step 3.
      expect(url, `${url} is not content-hashed`).toMatch(/-[A-Za-z0-9_-]{8}\.(js|css)$/)
    }

    // Chromium only fetches a source map with devtools open, so "the browser
    // did not ask for one" is not the same as "the host will not serve one".
    const entry = assets.find((url) => /\/index-[A-Za-z0-9_-]{8}\.js$/.test(url))
    expect(entry, `no entry chunk among ${assets.join(', ')}`).toBeTruthy()
    const map = await request.get(`${entry}.map`)
    expect(map.status(), 'a public source map is still being served').not.toBe(200)
  })

  // ── Scenario 5 ────────────────────────────────────────────────────────
  test('nothing personal is stored by a service worker or a shared cache', async ({ page }) => {
    const responses: { url: string; cacheControl: string | undefined }[] = []
    page.on('response', (response) => {
      const url = response.url()
      if (url.includes('/helixhr') || url.includes('/api/method/')) {
        responses.push({ url, cacheControl: response.headers()['cache-control'] })
      }
    })

    await page.goto('/helixhr/')
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    await page.waitForLoadState('networkidle')

    const workers = await page.evaluate(async () =>
      'serviceWorker' in navigator ? (await navigator.serviceWorker.getRegistrations()).length : 0,
    )
    expect(workers, 'the portal registers no service worker by design').toBe(0)
    expect(await page.evaluate(async () => (await caches.keys()).length)).toBe(0)

    for (const { url, cacheControl } of responses) {
      if (url.includes('/assets/')) continue
      expect(cacheControl, `${url} has no Cache-Control`).toBeTruthy()
      expect(cacheControl?.toLowerCase(), `${url} is publicly cacheable`).not.toContain('public')
    }
  })

  // ── Step 8, as far as a test on this host can see it ───────────────────
  test('every response carries the security headers the app sets', async ({ page }) => {
    const response = await page.goto('/helixhr/')
    const headers = response!.headers()
    expect(headers['x-content-type-options']).toBe('nosniff')
    expect(headers['content-security-policy']).toContain("frame-ancestors 'none'")
    expect(headers['referrer-policy']).toBeTruthy()
    expect(headers['permissions-policy']).toBeTruthy()
    // The shell carries the signed-in bootstrap; no cache may keep it.
    expect(headers['cache-control']).toContain('no-store')
    // HSTS is deliberately absent over plain HTTP -- see
    // helixhr/utils.py::set_security_headers. The HTTPS half is a host-only
    // sign-off (docs/runbook.md) and preflight's `check_public_endpoint`.
    expect(headers['strict-transport-security']).toBeUndefined()
  })

  // The policy is Report-Only: nothing it names is blocked, so the nonce
  // contract is asserted directly -- the header's nonce is the nonce of every
  // script, style and preload tag in that response, and a second request gets
  // a different one. A mismatch would show up as a violation (cspGuard in
  // fixtures.ts) the moment the policy is enforced.
  test('the shell carries a fresh nonce on every script, style and preload tag', async ({ request }) => {
    const nonces: string[] = []
    for (const path of ['/helixhr/leave', '/helixhr/leave']) {
      const response = await request.get(path)
      const policy = response.headers()['content-security-policy-report-only']
      expect(policy, 'no Report-Only policy on the shell').toContain("'strict-dynamic'")
      expect(policy).toContain("object-src 'none'")
      const nonce = /'nonce-([^']+)'/.exec(policy)?.[1]
      expect(nonce, 'no nonce in the policy').toBeTruthy()
      nonces.push(nonce!)

      const html = await response.text()
      const tags = html.match(/<(?:script|style)\b[^>]*>|<link\b[^>]*rel="(?:stylesheet|modulepreload)"[^>]*>/g) || []
      // The module entry, the CSRF script, the boot script, preloads and the stylesheet.
      expect(tags.length).toBeGreaterThanOrEqual(5)
      for (const tag of tags) expect(tag, `${tag} lacks the nonce`).toContain(`nonce="${nonce}"`)
    }
    expect(nonces[0]).not.toBe(nonces[1])
  })

  test('the shell preloads the hashed latin font the stylesheet names, and the browser reuses it', async ({
    page,
    request,
  }) => {
    const fontFetches: string[] = []
    page.on('request', (r) => {
      if (r.resourceType() === 'font') fontFetches.push(new URL(r.url()).pathname)
    })
    const html = await (await request.get('/helixhr/leave')).text()
    const preloads = html.match(/<link\b[^>]*rel="preload"[^>]*>/g) || []
    expect(preloads, 'exactly the latin face is preloaded').toHaveLength(1)
    const tag = preloads[0]
    expect(tag).toContain('as="font"')
    expect(tag).toContain('type="font/woff2"')
    expect(tag).toContain('crossorigin')
    const href = /href="([^"]+)"/.exec(tag)![1]
    expect(href).toMatch(/^\/assets\/helixhr\/helixhr\/assets\/archivo-latin-v25-[A-Za-z0-9_-]{8}\.woff2$/)

    const css = /rel="stylesheet"[^>]*href="([^"]+)"/.exec(html)?.[1] ?? ''
    const stylesheet = await (await request.get(css)).text()
    expect(stylesheet, 'the stylesheet names a different font file').toContain(href.split('/').pop()!)

    await page.goto('/helixhr/leave')
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    await page.waitForLoadState('networkidle')
    // One request for the file: the preload was used, not fetched twice.
    expect(fontFetches.filter((url) => url === href)).toHaveLength(1)
  })

  test('a Desk page keeps only the frame-ancestors policy', async ({ request }) => {
    const response = await request.get('/app')
    const headers = response.headers()
    expect(headers['content-security-policy']).toBe("frame-ancestors 'none'")
    expect(headers['content-security-policy-report-only']).toBeUndefined()
  })

  // A second tab keeps the signed-out user's pages on screen (and in bfcache)
  // until some call happens to fail; the BroadcastChannel in lib/session.js
  // sends it to sign-in as soon as the first tab signs out. A session of its
  // own, because signing out kills the one the suite shares.
  test('signing out in one tab sends every other tab to sign-in', async ({ page }) => {
    const api = await request.newContext({
      baseURL: process.env.BASE_URL || 'http://localhost:8000',
      extraHTTPHeaders: { Host: process.env.SITE_HOST || 'test_site' },
    })
    const login = await api.post('/api/method/login', {
      form: {
        usr: 'employee@helixhr.test',
        pwd: process.env.TEST_USER_PASSWORD || 'Helixhr-Test-Fixture-2026!',
      },
    })
    expect(login.ok()).toBeTruthy()
    const state = await api.storageState()
    await api.dispose()
    const context = page.context()
    await context.clearCookies()
    await context.addCookies(state.cookies)

    const other = await context.newPage()
    for (const tab of [page, other]) {
      await tab.setViewportSize({ width: 1440, height: 900 })
      await tab.goto('/helixhr')
      await expect(tab.getByRole('heading', { level: 1 })).toBeVisible()
    }

    await page.getByRole('button', { name: 'Sign out' }).click()
    await other.waitForURL(/\/login/, { timeout: 2000 })
  })

  // ── Accessibility items carried over from U3..U8 ───────────────────────
  test("a dialog's close control has an accessible name", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 })
    await page.goto('/helixhr/')
    await page.getByRole('button', { name: 'More' }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible()
    await expect(dialog.getByRole('button', { name: 'Close' })).toBeVisible()
    // And nothing inside it is left nameless.
    const nameless = await dialog.evaluate((node) =>
      [...node.querySelectorAll('button')].filter(
        (button) => !button.textContent?.trim() && !button.getAttribute('aria-label'),
      ).length,
    )
    expect(nameless).toBe(0)
  })

  test('a leave row link is a 44px target in its own right', async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 })
    await page.goto('/helixhr/leave')
    await expect(page.getByRole('heading', { level: 1, name: 'Leave' })).toBeVisible()
    const links = page.locator('li a[href^="/helixhr/leave/"]')
    const count = await links.count()
    test.skip(count === 0, 'this fixture has no leave rows')
    for (let index = 0; index < count; index += 1) {
      const box = await links.nth(index).boundingBox()
      expect(box!.height, `leave row link ${index} is ${box!.height}px tall`).toBeGreaterThanOrEqual(44)
    }
  })

  // The focus ring, the 2px fallback corner, touch input size, reduced motion
  // and keyboard scrolling all come from index.css, so each is read off the
  // computed style of the shipped page rather than the stylesheet text.
  test('keyboard focus shows the portal ring on a frappe-ui Button and a dialog close', async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 })
    await page.goto('/helixhr/leave')
    await page.getByRole('button', { name: 'Ask for leave' }).click()
    const dialog = page.getByRole('dialog', { name: 'Ask for leave' })
    await expect(dialog).toBeVisible()

    for (const target of [dialog.getByRole('button', { name: 'Close' }), dialog.getByRole('button', { name: 'Cancel' })]) {
      await tabTo(page, target)
      expect(await ringOf(target)).toEqual({ style: 'solid', color: 'rgb(26, 23, 20)', width: '3px' })
    }
  })

  test('keyboard focus inside the field is the signal yellow', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    await page.goto('/helixhr/timesheet')
    const next = page.getByRole('button', { name: 'Next week' })
    await expect(next).toBeVisible()
    await tabTo(page, next)
    expect(await ringOf(next)).toEqual({ style: 'solid', color: 'rgb(255, 210, 74)', width: '3px' })
  })

  test('a programmatic focus target is not ringed, and a rounded control keeps its radius on focus', async ({ page }) => {
    await page.goto('/helixhr/')
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    // Route changes focus <main tabindex="-1">; after a keyboard navigation
    // that focus matches :focus-visible, and it must stay quiet.
    await page.keyboard.press('Tab')
    await page.locator('main').focus()
    expect(await ringOf(page.locator('main'))).toMatchObject({ color: 'rgba(0, 0, 0, 0)' })

    await page.evaluate(() => {
      const chip = document.createElement('button')
      chip.id = 'probe-chip'
      chip.className = 'rounded-full border px-4'
      chip.textContent = 'chip'
      document.body.append(chip)
    })
    const chip = page.locator('#probe-chip')
    await tabTo(page, chip)
    expect(await chip.evaluate((node) => getComputedStyle(node).borderRadius)).toBe('9999px')
  })

  test('form controls are at least 16px under a coarse pointer, so iOS does not zoom', async ({ browser }) => {
    const context = await browser.newContext({
      storageState: 'tests/.auth/employee.json',
      viewport: { width: 390, height: 844 },
      hasTouch: true,
      isMobile: true,
    })
    const page = await context.newPage()
    await page.goto('/helixhr/profile/contact')
    const mobile = page.getByTestId('profile-editable-cell_number').getByLabel('Mobile')
    await expect(mobile).toBeVisible()
    expect(await mobile.evaluate((node) => parseFloat(getComputedStyle(node).fontSize))).toBeGreaterThanOrEqual(16)
    await context.close()
  })

  test('reduced motion slows a spinner without stopping it and keeps colour transitions', async ({ browser }) => {
    const context = await browser.newContext({
      storageState: 'tests/.auth/employee.json',
      viewport: { width: 390, height: 844 },
      reducedMotion: 'reduce',
    })
    const page = await context.newPage()
    await page.goto('/helixhr/leave')
    await expect(page.getByRole('heading', { level: 1, name: 'Leave' })).toBeVisible()

    await page.evaluate(() => {
      const spinner = document.createElement('span')
      spinner.id = 'probe-spinner'
      spinner.className = 'animate-spin'
      document.body.append(spinner)
    })
    const spin = await page.locator('#probe-spinner').evaluate((node) => {
      const animation = node.getAnimations()[0]
      return { state: animation?.playState, seconds: parseFloat(getComputedStyle(node).animationDuration) }
    })
    expect(spin.state).toBe('running')
    expect(spin.seconds).toBeGreaterThan(1)

    const link = page.locator('a:visible').first()
    await expect(link).toBeVisible()
    expect(await link.evaluate((node) => getComputedStyle(node).transitionDuration)).toBe('0.2s')

    // The sheet's scale-in is movement, so it is off here.
    await page.getByRole('button', { name: 'Ask for leave' }).click()
    const sheet = page.locator('.dialog-content')
    await expect(sheet).toBeVisible()
    expect(await sheet.evaluate((node) => getComputedStyle(node).animationName)).toBe('none')
    await context.close()
  })

  test('keyboard focus on a long form never lands under the fixed bars at 390x844', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    await page.goto('/helixhr/profile/contact')
    await page.waitForLoadState('networkidle')
    // A value this run has not used, so the sticky action bar is on screen.
    await page
      .getByTestId('profile-editable-cell_number')
      .getByLabel('Mobile')
      .fill(`+1-555-${String(Date.now() % 10000).padStart(4, '0')}`)
    const bar = page.locator('.action-bar')
    await expect(bar).toBeVisible()

    for (let press = 0; press < 40; press += 1) {
      await page.keyboard.press('Tab')
      // WebKit scrolls the focused field into view on the next frame.
      await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))))
      const covered = await page.evaluate(() => {
        const focused = document.activeElement as HTMLElement
        if (!focused || focused === document.body) return null
        // The bars themselves, and the links in them, are what covers.
        if (focused.closest('.action-bar, nav[aria-label="Main"], header')) return null
        const barTop = document.querySelector('.action-bar')!.getBoundingClientRect().top
        const bottom = focused.getBoundingClientRect().bottom
        return bottom > barTop + 1 ? `${focused.tagName} ends at ${bottom}, bar starts at ${barTop}` : null
      })
      expect(covered, `Tab ${press + 1}`).toBeNull()
    }
  })
})

// Plan 2026-10-17-001 U14 (R4, KTD4). The toast UI is reka-ui's Toast, kept
// out of the eager chunk: AppShell fetches `Toaster-<hash>.js` on the first
// idle callback, or sooner if a message is queued first. The init script
// holds every idle callback until the test releases it, so "before idle" is
// a state the test can stand in rather than a race it hopes to win.
function holdIdleCallbacks() {
  const held: Array<() => void> = []
  const w = window as unknown as {
    requestIdleCallback: (callback: IdleRequestCallback) => number
    __runIdle: () => void
  }
  w.requestIdleCallback = (callback) => {
    held.push(() => callback({ didTimeout: false, timeRemaining: () => 50 } as IdleDeadline))
    return held.length
  }
  w.__runIdle = () => held.splice(0).forEach((run) => run())
}

const isToasterChunk = (url: string) => url.startsWith(`${ASSET_PREFIX}Toaster-`) && url.endsWith('.js')

test.describe('toaster loading', () => {
  test.beforeEach(async ({}, testInfo) => {
    test.skip(!testInfo.project.name.startsWith('employee'), 'employee-only scenarios')
  })

  test('the cold load fetches no Toaster chunk before idle, and fetches it once after', async ({
    page,
  }) => {
    await page.addInitScript(holdIdleCallbacks)
    const requested = scriptUrls(page)

    await page.goto('/helixhr/')
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    await page.waitForLoadState('networkidle')
    expect(requested.filter(isToasterChunk), 'the Toaster rode in with the cold load').toEqual([])
    await expect(page.locator('[data-toast-live]')).toHaveCount(0)

    await page.evaluate(() => (window as unknown as { __runIdle: () => void }).__runIdle())
    await expect.poll(() => requested.filter(isToasterChunk).length).toBe(1)
    // Mounted: both live regions now exist, empty, before any message.
    await expect(page.locator('[data-toast-live]')).toHaveCount(2)
    await page.waitForLoadState('networkidle')
    expect(requested.filter(isToasterChunk).length, 'fetched once').toBe(1)
  })
})

test.describe('toaster queue', () => {
  test.beforeEach(async ({}, testInfo) => {
    // Signs in as HR itself (the export menu is the first real caller); once
    // per run is enough.
    test.skip(testInfo.project.name !== 'employee', 'run once, as HR, from the employee project')
  })

  test('a message sent before the Toaster mounts is shown and announced once it does', async ({
    browser,
  }) => {
    const context = await browser.newContext({ storageState: 'tests/.auth/hr.json' })
    const page = await context.newPage()
    await page.addInitScript(holdIdleCallbacks)

    // Hold the chunk too, so the message provably lands in the queue first.
    let release: () => void = () => {}
    const held = new Promise<void>((resolve) => {
      release = resolve
    })
    const requested: string[] = []
    await page.route(/\/Toaster-[\w-]{8}\.js$/, async (route) => {
      requested.push(route.request().url())
      await held
      return route.continue()
    })
    // A real flow: Export answered "Queued" (stubbed; a large export is not a
    // fixture), which the export menu reports through `notify`.
    await page.route('**/api/method/helixhr.api.request_export', (route) =>
      route.fulfill({ json: { message: { status: 'Queued' } } }),
    )
    await page.route('**/api/method/helixhr.api.list_my_exports*', (route) =>
      route.fulfill({ json: { message: [] } }),
    )

    await page.goto('/helixhr/reports/leave_ledger?from_date=2000-01-01&to_date=2100-01-01')
    await expect(page.getByRole('heading', { name: 'Leave ledger', exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Export', exact: true }).click()
    await page.getByRole('button', { name: /CSV/ }).click()

    // The queued message asked for the chunk itself, idle still held.
    await expect.poll(() => requested.length).toBe(1)
    await expect(page.getByTestId('toast')).toHaveCount(0)

    release()
    const message = "This export is large, so it's being prepared."
    await expect(page.getByTestId('toast')).toContainText(message)
    await expect(page.locator('[data-toast-live="polite"]')).toContainText(message)
    await context.close()
  })
})

// Plan 2026-10-17-001 U5 (R4, KTD4). The command palette carries the copied
// Command components and reka-ui's Listbox, so it is fetched on its first
// open as `CommandPalette-<hash>.js` -- never with the cold load, and once.
const isPaletteChunk = (url: string) =>
  url.startsWith(`${ASSET_PREFIX}CommandPalette-`) && url.endsWith('.js')

test.describe('command palette loading', () => {
  test.beforeEach(async ({}, testInfo) => {
    test.skip(!testInfo.project.name.startsWith('employee'), 'employee-only scenarios')
  })

  test('the cold load fetches no palette chunk; the first open fetches one, the second none', async ({
    page,
  }) => {
    const requested = scriptUrls(page)
    await page.goto('/helixhr/')
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    await page.waitForLoadState('networkidle')
    expect(requested.filter(isPaletteChunk), 'the palette rode in with the cold load').toEqual([])

    const palette = page.getByRole('dialog', { name: 'Search' })
    await page.keyboard.press('ControlOrMeta+k')
    await expect(palette).toBeVisible()
    await expect.poll(() => requested.filter(isPaletteChunk).length).toBe(1)
    await page.keyboard.press('Escape')
    await expect(palette).toHaveCount(0)

    await page.keyboard.press('ControlOrMeta+k')
    await expect(palette).toBeVisible()
    await page.waitForLoadState('networkidle')
    expect(requested.filter(isPaletteChunk).length, 'fetched once').toBe(1)
  })

  // Review fix: a failed chunk (a flaky network, or a deploy that rotated
  // the hashed names) is retried once, and a second failure leaves Ctrl-K
  // working rather than swallowed by a palette that never mounted. The
  // retry carries a query string (browsers cache a failed import), which
  // the route pattern matches too. WebKit's import error names no URL, so it
  // has no fresh URL to ask for: there the chunk returns only with a reload,
  // and the shell says so instead of swallowing Ctrl-K (AppShell.vue `lazy`).
  test('a palette chunk that fails once is retried, and Ctrl-K opens it', async ({ page, browserName }) => {
    test.skip(browserName === 'webkit', "WebKit's import error names no URL to retry; the next test covers its path")
    let aborted = 0
    await page.route(/\/CommandPalette-[\w-]{8}\.js(\?.*)?$/, (route) => {
      if (aborted < 1) {
        aborted += 1
        return route.abort()
      }
      return route.continue()
    })
    await page.goto('/helixhr/')
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    await page.waitForLoadState('networkidle')

    await page.keyboard.press('Control+k')
    await expect(page.getByRole('dialog', { name: 'Search' })).toBeVisible()
    expect(aborted).toBe(1)
  })

  test('after the palette chunk fails twice, a later Ctrl-K loads it again', async ({ page, browserName }) => {
    let aborted = 0
    let failing = true
    await page.route(/\/CommandPalette-[\w-]{8}\.js(\?.*)?$/, (route) => {
      if (failing) {
        aborted += 1
        return route.abort()
      }
      return route.continue()
    })
    await page.goto('/helixhr/')
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    await page.waitForLoadState('networkidle')

    const palette = page.getByRole('dialog', { name: 'Search' })
    await page.keyboard.press('Control+k')
    // WebKit repeats its remembered failure without a second request.
    await expect.poll(() => aborted).toBe(browserName === 'webkit' ? 1 : 2)
    await expect(page.getByTestId('toast').getByText("Search didn't load.")).toBeVisible()
    await expect(palette).toHaveCount(0)

    failing = false
    if (browserName === 'webkit') {
      // Only a reload brings the chunk back here, which the message says. A
      // reload is not asserted: WebKit reuses a load Playwright blocked a
      // moment earlier, which no real network failure does. What is pinned is
      // that Ctrl-K is not wedged behind a palette that never mounted.
      await page.keyboard.press('Control+k')
      await expect(palette).toHaveCount(0)
      await expect(page.getByTestId('toast').getByText("Search didn't load.").first()).toBeVisible()
      return
    }
    await page.keyboard.press('Control+k')
    await expect(palette).toBeVisible()
  })
})
