import { test, expect } from './fixtures'

// Plan 2026-10-17-001 U1 (R22). Every identity opens every route its own
// bootstrap lets it reach, and no route may log a console error or throw.
// `tests/audit-shots.mjs` (U18) logs the same thing for human review; this is
// the asserting half.
//
// Read-only and per-identity: each project signs in as its own hat and visits
// only what the rail would offer that hat, so it is safe in every project's
// `testMatch` without running somebody else's flow.

type Bootstrap = Record<string, unknown>

// [path, gate(bootstrap)]. The gates mirror the rail's filter in
// AppShell.vue's `navItems` and the list in tests/audit-shots.mjs: a route
// the rail would not offer this identity is not visited.
const linked = (b: Bootstrap) => Boolean(b.employee)
const ROUTES: [string, (b: Bootstrap) => boolean][] = [
  ['/', () => true],
  ['/notifications', linked],
  ['/leave', linked],
  ['/timesheet', linked],
  ['/timesheet/history', linked],
  ['/my-projects', linked],
  ['/attendance', linked],
  ['/requests', linked],
  ['/requests?tab=work', (b) => Boolean(b.can_handle_requests || b.can_work_requests)],
  ['/payslips', linked],
  ['/holidays', linked],
  ['/documents', linked],
  ['/directory', linked],
  ['/profile', linked],
  ['/team', (b) => Boolean(b.has_reports)],
  ['/roster', (b) => linked(b) || Boolean(b.can_roster_everyone)],
  ['/approvals', (b) => Boolean(b.can_approve || b.can_oversee_timesheets)],
  ['/people', (b) => Boolean(b.can_see_people)],
  ['/reports', (b) => Boolean(b.can_run_reports || b.can_admin_portal)],
  ['/organisation', (b) => Boolean(b.can_see_organisation)],
  ['/projects', (b) => Boolean(b.can_see_projects)],
  ['/settings', (b) => Boolean(b.can_configure || b.can_admin_portal)],
  ['/email-templates', (b) => Boolean(b.can_edit_email_templates)],
]

test('every route this identity can reach loads without a console error', async ({ page }) => {
  // One browser pass per route across the whole rail.
  test.setTimeout(180_000)

  const response = await page.request.get('/api/method/helixhr.api.get_portal_bootstrap')
  expect(response.ok(), `bootstrap: ${response.status()}`).toBe(true)
  const bootstrap: Bootstrap = (await response.json()).message || {}
  const paths = ROUTES.filter(([, gate]) => gate(bootstrap)).map(([path]) => path)
  expect(paths.length).toBeGreaterThan(0)

  let current = ''
  const errors: string[] = []
  page.on('console', (message) => {
    if (message.type() !== 'error') return
    const text = message.text().split('\n')[0]
    // WebKit says so about every Report-Only policy that names no report
    // endpoint, which the portal's does not have yet. It is not an app error.
    if (text.includes('was delivered in report-only mode, but does not specify')) return
    errors.push(`${current}: ${text}`)
  })
  page.on('pageerror', (error) => errors.push(`${current}: ${error.message.split('\n')[0]}`))

  for (const path of paths) {
    current = path
    await page.goto(`/helixhr${path}`)
    await page.waitForLoadState('networkidle')
  }

  expect(errors, `visited ${paths.join(', ')}\n${errors.join('\n')}`).toEqual([])
})

// A failed request is already on screen as AsyncState's retry panel, and the
// section logs it once. Its rejection from the page's own fetch is not an
// uncaught error, so nothing else may reach the console as one.
test('a failed team load shows the retry panel and throws nothing', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'manager', 'Team is the manager capability shape')
  const uncaught: string[] = []
  page.on('pageerror', (error) => uncaught.push(error.message.split('\n')[0]))
  page.on('console', (message) => {
    if (message.type() === 'error' && /Uncaught \(in promise\)/.test(message.text())) {
      uncaught.push(message.text().split('\n')[0])
    }
  })
  await page.route('**/api/method/helixhr.api.get_my_team_week*', (route) =>
    route.fulfill({
      status: 500,
      contentType: 'application/json',
      body: JSON.stringify({ exc_type: 'ValidationError', _server_messages: '[]' }),
    }),
  )
  await page.goto('/helixhr/team')
  await expect(page.getByRole('button', { name: 'Retry' })).toBeVisible()
  await page.waitForLoadState('networkidle')
  expect(uncaught).toEqual([])
})
