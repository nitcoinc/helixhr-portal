import { test, expect, request } from './fixtures'

const SITE_HOST = process.env.SITE_HOST || 'test_site'
const PASSWORD = process.env.TEST_USER_PASSWORD || 'Helixhr-Test-Fixture-2026!'

test.describe('guest', () => {
  test.use({ storageState: { cookies: [], origins: [] } })

  test('is redirected to /login', async ({ page }) => {
    await page.goto('/helixhr')
    await expect(page).toHaveURL(/\/login/)
  })
})

test.describe('employee', () => {
  // Every describe block in this file runs under both the 'employee' and
  // 'manager' projects by default (Playwright doesn't scope a spec file to
  // one project just because a describe shares its name). Before U4 that
  // was harmless -- both projects saw the same placeholder text -- but a
  // real, person-specific name now makes it a real bug: this test must
  // only run logged in as the employee.
  test('sees real dashboard data: name, manager, leave card (R6)', async ({ page }, testInfo) => {
    test.skip(!testInfo.project.name.startsWith('employee'), 'employee-only scenario')
    await page.goto('/helixhr')
    await expect(page).not.toHaveURL(/\/login/)

    // Designation/department aren't set on the fixture employee (see
    // helixhr/tests/utils.py's make_test_employee_and_manager docstring
    // for why) -- name and manager are enough to prove real API data
    // reaches the screen; the Python test covers the field-by-field
    // shape of get_dashboard directly.
    await expect(page.getByRole('heading', { name: 'Employee' })).toBeVisible()
    await expect(page.getByText(/Reports to Manager/)).toBeVisible()

    // U6's setup_playwright_fixtures gives the employee a real 5-day
    // Casual Leave allocation, so the card shows a real number now
    // instead of the pre-U6 empty state -- asserted as "some number",
    // not literally 5: leave.spec.ts's own "apply for leave" run against
    // this same fixture legitimately spends a day of that same balance,
    // and Playwright doesn't guarantee spec run order.
    //
    // The card is "Leave left" since the week-spine redesign moved the
    // balances into a reference rail; it was "Leave balance" when the
    // dashboard was a grid of equal-weight stat cards.
    const leaveCard = page.getByRole('link', { name: /Leave left/ })
    await expect(leaveCard).toBeVisible()
    await expect(leaveCard.getByText(/^[0-9](\.5)?$/)).toBeVisible()
  })

  // Home's date is the user's company day, not the browser's. The browser is
  // in Los Angeles at 12:00 on the 14th; the user's zone is Kolkata, where it
  // is already 01:30 on the 15th.
  test("the date on Home is the user's day, whatever zone the browser is in", async ({
    browser,
  }, testInfo) => {
    test.skip(!testInfo.project.name.startsWith('employee'), 'employee-only scenario')
    const context = await browser.newContext({
      storageState: 'tests/.auth/employee.json',
      timezoneId: 'America/Los_Angeles',
      locale: 'en-GB',
    })
    const page = await context.newPage()
    await page.clock.install({ time: new Date('2026-12-14T20:00:00Z') })
    await page.route('**/api/method/helixhr.api.get_portal_bootstrap*', async (route) => {
      const response = await route.fetch()
      const body = await response.json()
      await route.fulfill({
        response,
        json: {
          ...body,
          message: { ...body.message, time_zone: 'Asia/Kolkata', today: '2026-12-15' },
        },
      })
    })
    await page.goto('/helixhr')
    await expect(page.getByRole('heading', { name: 'Employee' })).toBeVisible()
    await expect(page.getByText(/^Tuesday,? 15 December$/).first()).toBeVisible()
    await expect(page.getByText(/Monday,? 14 December/)).toHaveCount(0)
    await context.close()
  })

  // P4-U5 scenario 6 / P4-R14. `ensure_celebration_fixtures` seeds one
  // colleague in the same company whose birthday is the 15th of whatever
  // month the run happens in, so this reads a name and a day off Home.
  test("shows this month's celebrations by day, with no year (R14)", async ({
    page,
  }, testInfo) => {
    test.skip(!testInfo.project.name.startsWith('employee'), 'employee-only scenario')
    await page.goto('/helixhr')

    const card = page.locator('[data-async-state^="celebrations:"]')
    await expect(card).toHaveAttribute('data-async-state', 'celebrations:ready')
    await expect(card.getByRole('heading', { name: 'Celebrating this month' })).toBeVisible()
    await expect(card.getByText('Celebration Birthday')).toBeVisible()
    // Day and month in the reader's own locale order ("15 Sep" in the India
    // office, "Sep 15" in the US one -- lib/dates.js pins no locale in
    // production on purpose), so the assertion accepts either.
    await expect(card.getByText(/^(15 [A-Za-z]+|[A-Za-z]+ 15)$/)).toBeVisible()
    // P4-KTD14: a birth year never reaches the client, so none can reach the
    // screen. Any four-digit run in this card would be one.
    expect(await card.innerText()).not.toMatch(/\d{4}/)
  })

  // P4-U9. HR manages the policy-link catalogue in Desk (`HelixHR Document
  // Link`), so the rail is a way into it, not a copy of /documents.
  test('the rail shows a few documents and the page holds the rest (P4-U9)', async ({
    page,
  }, testInfo) => {
    test.skip(!testInfo.project.name.startsWith('employee'), 'employee-only scenario')
    await page.goto('/helixhr')

    const card = page.locator('section[aria-labelledby="dashboard-documents-heading"]')
    await expect(card).toBeVisible()

    const links = card.locator('ul li a')
    const shown = await links.count()
    expect(shown).toBeGreaterThan(0)
    expect(shown, 'the rail card is bounded at five').toBeLessThanOrEqual(5)

    // Every row is an external destination that opens in its own tab, and it
    // says so: without `noopener` the opened page can reach back through
    // `window.opener`. The scheme is guaranteed server-side (a
    // `javascript:` link is refused at save), so this asserts the client
    // kept that guarantee rather than re-testing the server.
    for (const link of await links.all()) {
      await expect(link).toHaveAttribute('href', /^https?:\/\//)
      await expect(link).toHaveAttribute('target', '_blank')
      await expect(link).toHaveAttribute('rel', /noopener/)
    }

    // The page that holds the rest and the search is one click away.
    await expect(card.getByRole('link', { name: /^All/ })).toHaveAttribute(
      'href',
      '/helixhr/documents',
    )
  })

  // The rule this card follows is the rail's own: a slot with nothing in it
  // does not render. Stubbed rather than seeded, because a site where HR has
  // added nothing yet is exactly the case that must not show an empty card.
  test('the documents card is absent when HR has added none (P4-U9)', async ({
    page,
  }, testInfo) => {
    test.skip(!testInfo.project.name.startsWith('employee'), 'employee-only scenario')
    await page.route('**/api/method/helixhr.api.get_dashboard*', async (route) => {
      const response = await route.fetch()
      const body = await response.json()
      body.message.documents = { items: [], more: 0 }
      await route.fulfill({ response, json: body })
    })
    await page.goto('/helixhr')

    // The page still rendered, so the absence below is not a blank page.
    await expect(page.getByRole('heading', { name: 'Needs you' })).toBeVisible()
    await expect(
      page.locator('section[aria-labelledby="dashboard-documents-heading"]'),
    ).toHaveCount(0)
  })
})

test.describe('manager', () => {
  test('sees the dashboard after login, not the login page', async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== 'manager', 'manager-only scenario')
    await page.goto('/helixhr')
    await expect(page).not.toHaveURL(/\/login/)
    await expect(page.getByRole('heading', { name: 'Manager' })).toBeVisible()
  })
})

test.describe('user with no active Employee', () => {
  // Not one of the two projects' storageState users -- logs in fresh via
  // the API, matching auth.setup.ts (R3, AE5).
  test.use({ storageState: { cookies: [], origins: [] } })

  test('sees the not-linked page, not the portal shell or a raw error', async ({
    page,
    baseURL,
  }) => {
    const api = await request.newContext({ baseURL, extraHTTPHeaders: { Host: SITE_HOST } })
    const login = await api.post('/api/method/login', {
      form: { usr: 'no-employee@helixhr.test', pwd: PASSWORD },
    })
    expect(login.ok()).toBeTruthy()
    const storageState = await api.storageState()
    await api.dispose()

    await page.context().addCookies(storageState.cookies)
    await page.goto('/helixhr')

    await expect(page).toHaveURL(/\/not-linked/)
    await expect(page.getByText('Your account is not set up')).toBeVisible()
  })
})

test.describe('HR Manager with no Employee record', () => {
  // The desk-only portal: Home, the role-scoped admin pages and a way to
  // Desk -- never the not-linked page an ordinary unlinked user gets.
  test.use({ storageState: { cookies: [], origins: [] } })

  test('gets the desk-only portal with an Open Desk button', async ({ page, baseURL }) => {
    const api = await request.newContext({ baseURL, extraHTTPHeaders: { Host: SITE_HOST } })
    const login = await api.post('/api/method/login', {
      form: { usr: 'hr-manager@helixhr.test', pwd: PASSWORD },
    })
    expect(login.ok()).toBeTruthy()
    const storageState = await api.storageState()
    await api.dispose()

    await page.context().addCookies(storageState.cookies)
    await page.goto('/helixhr')

    await expect(page.locator('[data-portal-state="desk-only"]')).toBeVisible()
    await expect(page.getByText('Your account is not set up')).toHaveCount(0)
    const desk = page.getByRole('link', { name: 'Open Desk' }).first()
    await expect(desk).toHaveAttribute('href', /\/desk$/)
    await expect(
      page.locator('[data-portal-state="desk-only"]').getByRole('link', { name: 'People' }),
    ).toBeVisible()

    // A page that reads "my" records is not reachable; it falls back to Home.
    await page.goto('/helixhr/leave')
    await expect(page).toHaveURL(/\/helixhr\/?$/)
    await expect(page.locator('[data-portal-state="desk-only"]')).toBeVisible()
  })
})

test.describe('Portal Admin with no Employee record', () => {
  // A portal-only role with no Desk lands on Email templates, never on the
  // not-linked page (`email-admin@helixhr.test`, seeded by
  // setup_playwright_fixtures).
  test.use({ storageState: { cookies: [], origins: [] } })

  test('lands on Email templates from any route', async ({ page, baseURL }) => {
    const api = await request.newContext({ baseURL, extraHTTPHeaders: { Host: SITE_HOST } })
    const login = await api.post('/api/method/login', {
      form: { usr: 'email-admin@helixhr.test', pwd: PASSWORD },
    })
    expect(login.ok()).toBeTruthy()
    const storageState = await api.storageState()
    await api.dispose()

    await page.context().addCookies(storageState.cookies)
    await page.goto('/helixhr')
    await expect(page).toHaveURL(/\/helixhr\/email-templates$/)
    await expect(page.getByRole('heading', { name: 'Email templates' })).toBeVisible()
    await expect(page.getByText('Your account is not set up')).toHaveCount(0)

    await page.goto('/helixhr/leave')
    await expect(page).toHaveURL(/\/helixhr\/email-templates$/)
  })
})

test.describe('dashboard week spine (redesign)', () => {
  test('shows the Monday..Sunday spine and the action queue', async ({ page }, testInfo) => {
    test.skip(!testInfo.project.name.startsWith('employee'), 'employee-only scenario')
    await page.goto('/helixhr')

    // Seven day cells, always, and the week is graspable without scrolling
    // sideways -- that is the whole argument of this layout, so it is worth
    // a test rather than an eyeball.
    const spine = page.getByRole('region', { name: 'This week' })
    await expect(spine).toBeVisible()
    for (const day of ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']) {
      await expect(spine.getByText(day, { exact: true })).toBeVisible()
    }
    await expect(spine.getByText(/hours logged this week/)).toBeVisible()

    // P2-U4 / P2-R12: the spine links at *this* week by its Monday, not at
    // "/timesheet", which resolves to whichever week is current when the
    // link is followed. Same identity the server uses.
    await expect(spine.getByRole('link', { name: 'Timesheet' })).toHaveAttribute(
      'href',
      /\/helixhr\/timesheet\/\d{4}-\d{2}-\d{2}$/,
    )

    // The queue either lists things to act on, each carrying its own verb,
    // or says so plainly. Both are correct; a blank region is not.
    const queue = page.getByRole('region', { name: 'Needs you' })
    await expect(queue).toBeVisible()
    const rows = queue.getByRole('listitem')
    if (await rows.count()) {
      // Every row goes to a *record*, never to a list page: P2-U4 gave each
      // item an exact destination, and action-queue-notifications.spec.ts
      // travels the two that matter.
      await expect(rows.first().getByRole('link')).toHaveAttribute(
        'href',
        /\/helixhr\/(leave|requests|timesheet|approvals)\/.+/,
      )
    } else {
      await expect(queue.getByText('Nothing needs you.')).toBeVisible()
    }
  })
})

// P3-U5 / R12. Home shows five queue rows and scrolls the rest. Stubbed, not
// seeded: the shape under test is the list's, and a seeded HR backlog of
// exactly twelve would drift with every other spec's fixtures.
function stubQueue(page, count) {
  return page.route('**/api/method/helixhr.api.get_dashboard*', async (route) => {
    const response = await route.fetch()
    const body = await response.json()
    const items = Array.from({ length: count }, (_, i) => ({
      id: `leave:STUB-${i}`,
      kind: 'leave',
      notification: null,
      title: `Stub leave request ${i + 1}`,
      detail: null,
      date: null,
      day: null,
      age_days: null,
      action: 'Review',
      owner: 'you',
      urgency: 'action',
      tone: 'action',
      to: { name: 'Approvals' },
    }))
    body.message.needs_you = { items, more: 0, waiting: [], waiting_more: 0 }
    await route.fulfill({ response, json: body })
  })
}

test.describe('five-row queue (R12)', () => {
  test('12 items: five visible, the rest scroll, View all (12) goes to Notifications', async ({
    page,
  }, testInfo) => {
    test.skip(!testInfo.project.name.startsWith('employee'), 'employee-only scenario')
    await stubQueue(page, 12)
    await page.goto('/helixhr')
    const queue = page.getByRole('region', { name: 'Needs you' })
    const list = queue.getByRole('list', { name: 'Needs you, scrollable' })
    await expect(list.getByRole('listitem')).toHaveCount(12)

    // Rows fully inside the list's own box -- not the page viewport, which
    // on a phone may not reach the list at all.
    const shownRows = () =>
      list.evaluate((el) => {
        const box = el.getBoundingClientRect()
        return [...el.children]
          .map((li, i) => [li.getBoundingClientRect(), i + 1])
          .filter(([r]) => r.top >= box.top - 1 && r.bottom <= box.bottom + 1)
          .map(([, n]) => n)
      })
    await expect.poll(shownRows).toEqual([1, 2, 3, 4, 5])

    // Keyboard-reachable, and scrolling reveals the last row.
    await expect(list).toHaveAttribute('tabindex', '0')
    await list.evaluate((el) => el.scrollTo(0, el.scrollHeight))
    await expect.poll(async () => (await shownRows()).at(-1)).toBe(12)

    // Plan 2026-10-17-001 U1 (EP-09): this employee has no Approvals page,
    // so their own queue's View all opens Notifications instead of a
    // route the rail does not offer them.
    const viewAll = queue.getByRole('link', { name: 'View all (12)' })
    await viewAll.click()
    await expect(page).toHaveURL(/\/helixhr\/notifications$/)
    await expect(page.getByRole('heading', { level: 1, name: 'Notifications' })).toBeVisible()
  })

  test('3 items: no scroll chrome and no View all', async ({ page }, testInfo) => {
    test.skip(!testInfo.project.name.startsWith('employee'), 'employee-only scenario')
    await stubQueue(page, 3)
    await page.goto('/helixhr')
    const queue = page.getByRole('region', { name: 'Needs you' })
    await expect(queue.getByRole('listitem')).toHaveCount(3)
    await expect(queue.getByRole('list', { name: /scrollable/ })).toHaveCount(0)
    await expect(queue.getByRole('link', { name: /View all/ })).toHaveCount(0)
  })
})

// P2-U2. Boot, and the four failure identities that used to look alike.

/** Every whitelisted method the page called, in order. */
function methodCalls(page) {
  const calls: string[] = []
  page.on('request', (request) => {
    const url = request.url()
    if (!url.includes('/api/method/')) return
    calls.push(decodeURIComponent(url.split('/api/method/')[1].split('?')[0]))
  })
  return calls
}

test.describe('portal bootstrap (P2-R20, P2-R21)', () => {
  test('a hard load asks who you are exactly once', async ({ page }, testInfo) => {
    test.skip(!testInfo.project.name.startsWith('employee'), 'employee-only scenario')
    const calls = methodCalls(page)

    await page.goto('/helixhr')
    await expect(page.getByRole('region', { name: 'This week' })).toBeVisible()

    // One bootstrap...
    expect(calls.filter((c) => c === 'helixhr.api.get_portal_bootstrap')).toHaveLength(1)
    // ...and none of the two calls it replaced. The router guard used to
    // run get_current_employee_info on every navigation and the shell
    // counted direct reports separately.
    expect(calls.filter((c) => c.includes('get_current_employee_info'))).toHaveLength(0)
    expect(calls.filter((c) => c === 'frappe.client.get_count')).toHaveLength(0)
  })
})

test.describe('a Guest keeps the page they asked for', () => {
  test.use({ storageState: { cookies: [], origins: [] } })

  test('carries the destination into the login redirect (P2-R12)', async ({ page }) => {
    await page.goto('/helixhr/leave')
    await expect(page).toHaveURL(/\/login/)
    // Not just "/login": the exact route has to survive signing in, or a
    // notification link is a link to the home page.
    expect(decodeURIComponent(page.url())).toContain('/helixhr/leave')
  })
})

test.describe('a failed portal service is not a broken account (P2-AE8)', () => {
  test('offers Retry, never "not set up", and resumes the requested page', async ({
    page,
  }, testInfo) => {
    test.skip(!testInfo.project.name.startsWith('employee'), 'employee-only scenario')
    const failing = '**/api/method/helixhr.api.get_portal_bootstrap*'
    await page.route(failing, (route) =>
      route.fulfill({
        status: 500,
        contentType: 'application/json',
        body: JSON.stringify({
          exc_type: 'InternalServerError',
          _server_messages: JSON.stringify([JSON.stringify({ message: 'Bootstrap exploded' })]),
        }),
      }),
    )

    await page.goto('/helixhr/requests')
    await expect(page).toHaveURL(/\/helixhr\/unavailable/)
    await expect(page.getByRole('heading', { name: 'We could not load your portal' })).toBeVisible()
    // The bug this guards: a 500 rendered as "your account is not set up",
    // which is both wrong and unactionable.
    await expect(page.getByText('Your account is not set up')).toHaveCount(0)

    await page.unroute(failing)
    await page.getByRole('button', { name: 'Retry' }).click()
    // Retry resumes the destination, it does not dump the user on Home.
    await expect(page).toHaveURL(/\/helixhr\/requests$/)
    await expect(page.getByRole('heading', { level: 1, name: 'Requests' })).toBeVisible()
  })
})

test.describe('an unknown portal route', () => {
  test('says so and offers a way home', async ({ page }, testInfo) => {
    test.skip(!testInfo.project.name.startsWith('employee'), 'employee-only scenario')
    await page.goto('/helixhr/leave/nope/not-a-route')
    await expect(page.getByRole('heading', { name: 'That page does not exist' })).toBeVisible()
    await page.getByRole('link', { name: 'Go to Home' }).click()
    await expect(page).toHaveURL(/\/helixhr\/?$/)
    await expect(page.getByRole('region', { name: 'This week' })).toBeVisible()
  })
})
