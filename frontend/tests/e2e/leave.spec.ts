import { test, expect, request, APIRequestContext, Page } from './fixtures'

// P2-U5. Leave, end to end: the ask sheet's server-derived preview, the
// manager's reason on a sent-back request, and withdrawal by lifecycle.
//
// The sent-back and withdrawable records are seeded through the API rather
// than produced by driving two identities through the UI. Both are *inputs*
// to what this file is about -- what the employee sees and may do about a
// decision that has already been made -- and the approval path itself is
// covered by timesheet-approval.spec.ts and the Python approval suite.

const SITE_HOST = process.env.SITE_HOST || 'test_site'
const PASSWORD = process.env.TEST_USER_PASSWORD || 'Helixhr-Test-Fixture-2026!'
const EMPLOYEE = 'employee@helixhr.test'
const MANAGER = 'manager@helixhr.test'

async function admin(baseURL: string): Promise<APIRequestContext> {
  const api = await request.newContext({ baseURL, extraHTTPHeaders: { Host: SITE_HOST } })
  await api.post('/api/method/login', { form: { usr: 'Administrator', pwd: 'admin' } })
  return api
}

async function asEmployee(baseURL: string): Promise<APIRequestContext> {
  const api = await request.newContext({ baseURL, extraHTTPHeaders: { Host: SITE_HOST } })
  await api.post('/api/method/login', { form: { usr: EMPLOYEE, pwd: PASSWORD } })
  return api
}

async function getValue(api: APIRequestContext, doctype: string, filters: object, field: string) {
  const response = await api.get(
    `/api/method/frappe.client.get_value?doctype=${encodeURIComponent(doctype)}&filters=` +
      encodeURIComponent(JSON.stringify(filters)) +
      `&fieldname=${field}`,
  )
  return (await response.json())?.message?.[field]
}

/** A calendar date `offset` days from today, kept inside the current year so
 * it stays inside the fixture's Leave Allocation period. Late in the year the
 * same offset is taken backwards instead; a back-dated request is as valid an
 * input to these assertions as a future one. */
function seedDate(offset: number) {
  const now = new Date()
  const forward = new Date(now.getFullYear(), now.getMonth(), now.getDate() + offset)
  const chosen =
    forward.getFullYear() === now.getFullYear()
      ? forward
      : new Date(now.getFullYear(), now.getMonth(), now.getDate() - offset)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${chosen.getFullYear()}-${pad(chosen.getMonth() + 1)}-${pad(chosen.getDate())}`
}

/** `seedDate`, moved on to the next Monday-Friday day: a decision that
 * submits the leave needs a working day to count. */
function seedWeekday(offset: number) {
  for (let extra = 0; ; extra++) {
    const date = seedDate(offset + extra)
    const day = new Date(`${date}T00:00:00Z`).getUTCDay()
    if (day !== 0 && day !== 6) return date
  }
}

/** Remove anything a previous run left on this date, then create one Leave
 * Application there **as the employee**, through the portal's own method.
 *
 * The identity is load-bearing rather than incidental. The Leave Application
 * permission is `if_owner`, and `_leave_reason` only returns comments written
 * by somebody other than the record's owner -- an Administrator-created record
 * is therefore both undeletable by the employee and unable to carry a
 * manager's reason, which is not the state any real record is ever in.
 */
async function seedLeave(
  api: APIRequestContext,
  employeeApi: APIRequestContext,
  employee: string,
  date: string,
  options: { sendBack?: string; reject?: string } = {},
) {
  const existing = await api.get(
    '/api/method/frappe.client.get_list?doctype=Leave%20Application&filters=' +
      encodeURIComponent(JSON.stringify({ employee, from_date: date })) +
      '&fields=' +
      encodeURIComponent(JSON.stringify(['name'])) +
      '&limit_page_length=0',
  )
  for (const row of (await existing.json())?.message || []) {
    await api.post('/api/method/frappe.client.delete', {
      data: { doctype: 'Leave Application', name: row.name },
    })
  }

  const created = await employeeApi.post('/api/method/helixhr.api.apply_for_leave', {
    data: {
      leave_type: 'Casual Leave',
      from_date: date,
      to_date: date,
      description: 'Seeded by leave.spec.ts',
    },
  })
  const name = (await created.json())?.message?.name
  expect(name, 'seeding a Leave Application should succeed').toBeTruthy()

  const decision = options.sendBack
    ? { action: 'Send Back', comment: options.sendBack }
    : options.reject
      ? { action: 'Reject', comment: options.reject }
      : null
  if (decision) {
    // Administrator is an authorized actor in act_on_approval, so this is the
    // real portal path a send-back takes -- not a raw status write. P2-U7
    // made the concurrency token mandatory, so the seed reads the record
    // first exactly as the Approvals screen does.
    //
    // P4-KTD1/P4-R3: the action is `Send Back`. It used to be `Reject`,
    // which *meant* send back and now means the opposite -- a terminal no
    // that submits the application (P4-R4). Seeding with the old name left a
    // Rejected leave here and asked why it had no "Edit and resend".
    const detail = await api.get(
      '/api/method/helixhr.api.get_approval_detail?kind=leave&name=' + encodeURIComponent(name),
    )
    const evidence = (await detail.json())?.message
    const sentBack = await api.post('/api/method/helixhr.api.act_on_approval', {
      data: {
        doctype: 'Leave Application',
        name,
        ...decision,
        expected_modified: evidence?.modified,
        expected_state: evidence?.state,
      },
    })
    expect(sentBack.ok(), await sentBack.text()).toBeTruthy()
  }
  return name
}

async function removeLeave(api: APIRequestContext, name: string) {
  if (!name) return
  await api.post('/api/method/frappe.client.delete', {
    data: { doctype: 'Leave Application', name },
  })
}

test.describe('employee', () => {
  test.beforeEach(async ({}, testInfo) => {
    test.skip(testInfo.project.name !== 'employee', 'employee-only scenarios')
  })

  // ── The ask sheet ─────────────────────────────────────────────────────
  test('the ask sheet shows the server-derived days and the approver before Send', async ({
    page,
  }) => {
    await page.goto('/helixhr/leave')
    await expect(page).not.toHaveURL(/\/login/)
    await expect(page.getByRole('heading', { name: 'Leave' })).toBeVisible()

    await page.getByRole('button', { name: 'Ask for leave' }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible()

    // The type is a radio chip carrying its own balance, not a select.
    const casual = dialog.getByRole('radio', { name: /^Casual/ })
    await expect(casual).toBeAttached()
    await dialog.locator('label').filter({ hasText: /^Casual/ }).click()
    await expect(casual).toBeChecked()
    // One-of-N: an arrow key moves the choice to the next type.
    const radios = dialog.getByRole('radiogroup', { name: /^Type/ }).getByRole('radio')
    if ((await radios.count()) > 1) {
      await casual.focus()
      await page.keyboard.press('ArrowRight')
      await expect(casual).not.toBeChecked()
      await page.keyboard.press('ArrowLeft')
      await expect(casual).toBeChecked()
    }

    // Server-derived, from HRMS's own get_number_of_leave_days -- the browser
    // never counts days itself (P2-U5 scenario 2).
    const preview = dialog.locator('[data-testid="leave-preview"]')
    await expect(preview).toContainText(/working days?/)
    await expect(preview).toContainText('Goes to Manager')

    // Named before sending, so nobody has to guess where it went.
    await expect(dialog.getByRole('button', { name: 'Send to Manager' })).toBeEnabled()

    // Half day collapses the request to one day: To follows From and is no
    // longer editable, and there is no third date field to fall out of step
    // with either of them (scenario 3).
    await dialog.getByText('Half day', { exact: false }).first().click()
    await expect(dialog.getByLabel('To')).toBeDisabled()
    await expect(dialog.getByLabel('Half-day date')).toHaveCount(0)
  })

  // ── Send is always reachable: it names what is missing ────────────────
  test('Send with no leave type focuses the type group and links its message', async ({ page }) => {
    let sent = 0
    await page.route('**/api/method/helixhr.api.get_leave_form_context*', async (route) => {
      const response = await route.fetch()
      const body = await response.json()
      body.message.types = []
      await route.fulfill({ response, json: body })
    })
    await page.route('**/api/method/helixhr.api.apply_for_leave', async (route) => {
      sent += 1
      await route.abort()
    })
    await page.goto('/helixhr/leave')
    await page.getByRole('button', { name: 'Ask for leave' }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog.getByText('You have no leave types allocated yet.')).toBeVisible()

    await dialog.getByRole('button', { name: /^Send/ }).click()

    const group = dialog.getByRole('radiogroup', { name: /^Type/ })
    await expect(group).toBeFocused()
    await expect(group).toHaveAttribute('aria-required', 'true')
    await expect(group).toHaveAttribute('aria-invalid', 'true')
    const message = dialog.getByText('Choose a leave type.')
    await expect(message).toBeVisible()
    await expect(group).toHaveAttribute('aria-describedby', (await message.getAttribute('id'))!)
    expect(sent).toBe(0)
  })

  test('mid-submit Send keeps focus, says it is sending, and a second press sends nothing', async ({
    page,
  }) => {
    let sent = 0
    await page.route('**/api/method/helixhr.api.apply_for_leave', async (route) => {
      sent += 1
      await new Promise((resolve) => setTimeout(resolve, 600))
      await route.fulfill({ json: { message: { name: 'stub' } } })
    })
    await page.goto('/helixhr/leave')
    await page.getByRole('button', { name: 'Ask for leave' }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog.getByRole('button', { name: 'Send to Manager' })).toBeVisible()

    await dialog.getByRole('button', { name: 'Send to Manager' }).click()
    const busy = dialog.getByRole('button', { name: 'Sending…' })
    await expect(busy).toHaveAttribute('aria-busy', 'true')
    await expect(busy).toHaveAttribute('aria-disabled', 'true')
    await expect(busy).toBeFocused()
    await busy.click({ force: true })
    await expect(dialog).toBeHidden()
    expect(sent).toBe(1)
  })

  // ── U1: the preview gates Send on a pending overdraw ──────────────────
  // The overdraw itself is asserted server-side in test_leave_flow.py; here
  // the preview response is stubbed so the UI contract (sentence shown,
  // Send disabled) does not depend on the fixture's live balance.
  test('an overdraw in the preview disables Send with one sentence', async ({ page }) => {
    const reason =
      "You have 3 days left and 2 already waiting for approval, so 2 more won't fit."
    await page.route('**/api/method/helixhr.api.get_leave_day_count*', async (route) => {
      await route.fulfill({
        contentType: 'application/json',
        body: JSON.stringify({
          message: {
            total_leave_days: 2,
            skipped: [],
            skipped_label: null,
            balance: 3,
            balance_after: 1,
            pending: 2,
            max_continuous: null,
            blocked_reason: reason,
          },
        }),
      })
    })

    await page.goto('/helixhr/leave')
    await page.getByRole('button', { name: 'Ask for leave' }).click()
    const dialog = page.getByRole('dialog')
    await dialog.locator('label').filter({ hasText: /^Casual/ }).click()

    await expect(dialog.locator('[data-testid="leave-blocked-reason"]')).toHaveText(reason)
    await expect(dialog.getByRole('button', { name: /^Send/ })).toBeDisabled()
  })

  // ── Scenario 1: the manager's reason, where the decision is ───────────
  test('a sent-back leave quotes the manager and offers Edit and resend', async ({
    page,
    baseURL,
  }) => {
    const api = await admin(baseURL!)
    const employeeApi = await asEmployee(baseURL!)
    const employee = await getValue(api, 'Employee', { user_id: EMPLOYEE }, 'name')
    const reason = 'Team offsite that day, can you shift it?'
    const name = await seedLeave(api, employeeApi, employee, seedDate(31), { sendBack: reason })

    try {
      await page.goto('/helixhr/leave')
      const row = page.locator('li', { hasText: 'Sent back' }).first()
      await expect(row).toBeVisible()
      await expect(row).toContainText(reason)
      await expect(row.getByRole('button', { name: 'Edit and resend' })).toBeVisible()

      // The same reason on the record's own URL, which is where Home and the
      // notification both land (P2-R12).
      await page.goto(`/helixhr/leave/${name}`)
      const detail = page.locator('[data-async-state^="leave-detail"]')
      await expect(detail).toContainText(reason)
      await expect(detail).toContainText('Sent back')

      // Edit and resend opens the ask sheet with the sent-back request's own
      // values already in it.
      await detail.getByRole('button', { name: 'Edit and resend' }).click()
      await expect(page.getByRole('dialog')).toBeVisible()
      await expect(page.getByRole('dialog').getByRole('radio', { name: /^Casual/ })).toBeChecked()
    } finally {
      await removeLeave(api, name)
      await employeeApi.dispose()
      await api.dispose()
    }
  })

  // ── Scenario 5: withdrawal is confirmed, and removes only that row ────
  test('withdrawing an open leave takes confirmation and then removes it', async ({
    page,
    baseURL,
  }) => {
    const api = await admin(baseURL!)
    const employeeApi = await asEmployee(baseURL!)
    const employee = await getValue(api, 'Employee', { user_id: EMPLOYEE }, 'name')
    let name = await seedLeave(api, employeeApi, employee, seedDate(35))

    try {
      await page.goto(`/helixhr/leave/${name}`)
      const detail = page.locator('[data-async-state^="leave-detail"]')
      await expect(detail).toContainText('Waiting for Manager')

      await detail.getByRole('button', { name: 'Withdraw' }).click()
      const confirm = page.getByRole('dialog')
      await expect(confirm).toContainText('Withdraw this leave request?')

      // Backing out leaves the record alone.
      await confirm.getByRole('button', { name: 'Keep it' }).click()
      await expect(page).toHaveURL(new RegExp(`/leave/${name}$`))

      await detail.getByRole('button', { name: 'Withdraw' }).click()
      await page.getByRole('dialog').getByRole('button', { name: 'Withdraw' }).click()

      // Back on the list, with the record gone and the balances refreshed
      // from the same single response.
      await expect(page).toHaveURL(/\/leave$/)
      await expect(page.locator('[data-async-state="leave-balances:ready"]')).toBeVisible()
      const gone = await getValue(api, 'Leave Application', { name }, 'name')
      expect(gone).toBeFalsy()
      name = ''
    } finally {
      await removeLeave(api, name)
      await employeeApi.dispose()
      await api.dispose()
    }
  })

  // ── Grouping and lifecycle copy ───────────────────────────────────────
  test('leave is grouped Coming up / Past rather than filtered by pills', async ({
    page,
    baseURL,
  }) => {
    const api = await admin(baseURL!)
    const employeeApi = await asEmployee(baseURL!)
    const employee = await getValue(api, 'Employee', { user_id: EMPLOYEE }, 'name')
    const name = await seedLeave(api, employeeApi, employee, seedDate(39))

    try {
      await page.goto('/helixhr/leave')
      await page.waitForLoadState('networkidle')

      // The four filter pills are gone; the grouping is a label over a run of
      // cards, which needs no interaction to read.
      await expect(page.getByRole('button', { name: 'Sent back', exact: true })).toHaveCount(0)
      const labels = page.locator('h2.label')
      await expect(labels.first()).toBeVisible()
      for (const text of await labels.allTextContents()) {
        expect(['Coming up', 'Past']).toContain(text.trim())
      }
    } finally {
      await removeLeave(api, name)
      await employeeApi.dispose()
      await api.dispose()
    }
  })

  // ── U14: a final rejection is history, with a way forward ─────────────
  test('a rejected future leave sits in Past with its reason and offers Apply again', async ({
    page,
    baseURL,
  }) => {
    const api = await admin(baseURL!)
    const employeeApi = await asEmployee(baseURL!)
    const employee = await getValue(api, 'Employee', { user_id: EMPLOYEE }, 'name')
    const reason = 'Quarter close, we need everyone that week.'
    const date = seedDate(43)
    const name = await seedLeave(api, employeeApi, employee, date, { reject: reason })
    let again = ''

    try {
      await page.goto('/helixhr/leave')
      const past = page.locator('div', { has: page.locator('h2.label', { hasText: 'Past' }) }).last()
      const row = past.locator('li', { hasText: reason })
      await expect(row).toBeVisible()
      await expect(
        page
          .locator('div', { has: page.locator('h2.label', { hasText: 'Coming up' }) })
          .last()
          .locator('li', { hasText: reason }),
      ).toHaveCount(0)

      await row.getByRole('button', { name: 'Apply again' }).click()
      const dialog = page.getByRole('dialog')
      await expect(dialog.getByRole('radio', { name: /^Casual/ })).toBeChecked()
      await expect(dialog.getByRole('textbox', { name: 'From (required)' })).toHaveValue(date)
      await expect(dialog.getByLabel('To')).toHaveValue(date)
      // Not the reason: the employee writes the case afresh.
      await expect(dialog.getByText('Seeded by leave.spec.ts')).toHaveCount(0)

      await dialog.getByRole('button', { name: /^Send/ }).click()
      await expect(dialog).toBeHidden()
      const rows = await api.get(
        '/api/method/frappe.client.get_list?doctype=Leave%20Application&filters=' +
          encodeURIComponent(JSON.stringify({ employee, from_date: date, status: 'Open' })) +
          '&fields=' +
          encodeURIComponent(JSON.stringify(['name'])),
      )
      again = (await rows.json())?.message?.[0]?.name || ''
      expect(again, 'Apply again should create a new Open application').toBeTruthy()
      expect(again).not.toBe(name)
    } finally {
      await removeLeave(api, again)
      await removeLeave(api, name)
      await employeeApi.dispose()
      await api.dispose()
    }
  })

  // ── Plan 2026-10-31-001 U13 (R25): who decided, by name ───────────────
  test('a leave the manager approved names the manager as the decider', async ({ page, baseURL }) => {
    const api = await admin(baseURL!)
    const employeeApi = await asEmployee(baseURL!)
    const managerApi = await request.newContext({ baseURL, extraHTTPHeaders: { Host: SITE_HOST } })
    await managerApi.post('/api/method/login', { form: { usr: MANAGER, pwd: PASSWORD } })
    const employee = await getValue(api, 'Employee', { user_id: EMPLOYEE }, 'name')
    const managerName = await getValue(api, 'User', { name: MANAGER }, 'full_name')
    const name = await seedLeave(api, employeeApi, employee, seedWeekday(51))

    try {
      // The manager's own Approve, through the method the screen calls, so
      // the stamp is the real one.
      const detail = await managerApi.get(
        '/api/method/helixhr.api.get_approval_detail?kind=leave&name=' + encodeURIComponent(name),
      )
      const evidence = (await detail.json())?.message
      const approved = await managerApi.post('/api/method/helixhr.api.act_on_approval', {
        data: {
          doctype: 'Leave Application',
          name,
          action: 'Approve',
          expected_modified: evidence?.modified,
          expected_state: evidence?.state,
        },
      })
      expect(approved.ok(), await approved.text()).toBeTruthy()

      await page.goto(`/helixhr/leave/${name}`)
      await expect(
        page.locator('[data-async-state^="leave-detail"]').getByTestId('leave-decided-by'),
      ).toHaveText(`Approved by ${managerName}`)
      // The list says the same on the record's own card.
      await page.goto('/helixhr/leave')
      await expect(
        page.locator('li', { has: page.locator(`a[href$="/leave/${name}"]`) }).getByTestId('leave-decided-by'),
      ).toHaveText(`Approved by ${managerName}`)
    } finally {
      if ((await getValue(api, 'Leave Application', { name }, 'docstatus')) === 1) {
        await api.post('/api/method/frappe.client.cancel', { data: { doctype: 'Leave Application', name } })
      }
      await removeLeave(api, name)
      await managerApi.dispose()
      await employeeApi.dispose()
      await api.dispose()
    }
  })

  test('a sent-back future leave still shows Edit and resend under Coming up', async ({
    page,
    baseURL,
  }) => {
    const api = await admin(baseURL!)
    const employeeApi = await asEmployee(baseURL!)
    const employee = await getValue(api, 'Employee', { user_id: EMPLOYEE }, 'name')
    const reason = 'Shift this by a week please.'
    const name = await seedLeave(api, employeeApi, employee, seedDate(47), { sendBack: reason })

    try {
      await page.goto('/helixhr/leave')
      const comingUp = page
        .locator('div', { has: page.locator('h2.label', { hasText: 'Coming up' }) })
        .last()
      const row = comingUp.locator('li', { hasText: reason })
      await expect(row.getByRole('button', { name: 'Edit and resend' })).toBeVisible()
    } finally {
      await removeLeave(api, name)
      await employeeApi.dispose()
      await api.dispose()
    }
  })
})

// The ask sheet is a form: a stray tap, Escape or Back must not throw away what
// was typed. Nothing here sends a request, so it also runs on the phone
// project.
test.describe('the ask sheet keeps what was typed', () => {
  test.beforeEach(async ({}, testInfo) => {
    test.skip(!testInfo.project.name.startsWith('employee'), 'employee-only scenarios')
  })

  const REASON = 'Family wedding, back on the Monday.'

  // A real history entry to go Back to: the push has to wait for the router's
  // first navigation, or it replaces that entry instead.
  async function pushRoute(page: Page, path: string) {
    await page.evaluate((to) => {
      const router = document.getElementById('app')!.__vue_app__.config.globalProperties.$router
      return router.isReady().then(() => router.push(to))
    }, path)
  }

  async function openAsk(page: Page) {
    await page.goto('/helixhr/leave')
    await page.getByRole('button', { name: 'Ask for leave' }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible()
    return dialog
  }

  test('a tap on the backdrop leaves the sheet open with the text intact', async ({ page }) => {
    const dialog = await openAsk(page)
    await dialog.getByLabel('Reason (optional)').fill(REASON)
    await page.mouse.click(5, 5)
    await expect(dialog).toBeVisible()
    await expect(dialog.getByLabel('Reason (optional)')).toHaveValue(REASON)
  })

  test('Escape on a dirty form asks; Keep returns to the field, Discard closes', async ({ page }) => {
    const dialog = await openAsk(page)
    const reason = dialog.getByLabel('Reason (optional)')
    await reason.fill(REASON)
    await page.keyboard.press('Escape')

    const prompt = dialog.getByTestId('sheet-discard-prompt')
    await expect(prompt).toBeVisible()
    await expect(prompt.getByRole('button', { name: 'Keep editing' })).toBeFocused()
    // Another Escape while it shows is Keep, never Discard.
    await page.keyboard.press('Escape')
    await expect(prompt).toHaveCount(0)
    await expect(dialog).toBeVisible()
    await expect(reason).toBeFocused()
    await expect(reason).toHaveValue(REASON)

    await page.keyboard.press('Escape')
    await expect(prompt).toBeVisible()
    await prompt.getByRole('button', { name: 'Keep editing' }).click()
    await expect(reason).toBeFocused()
    await expect(reason).toHaveValue(REASON)

    await dialog.getByRole('button', { name: 'Cancel' }).click()
    await prompt.getByRole('button', { name: 'Discard' }).click()
    await expect(dialog).toHaveCount(0)
  })

  test('Escape on a clean form closes it without asking', async ({ page }) => {
    const dialog = await openAsk(page)
    await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
  })

  test('one real Escape on a dirty sheet shows exactly one prompt, and it stays', async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== 'employee', 'Chromium desktop: the CloseWatcher also sees this key')
    const dialog = await openAsk(page)
    await dialog.getByLabel('Reason (optional)').fill(REASON)
    await page.keyboard.press('Escape')
    const prompt = dialog.getByTestId('sheet-discard-prompt')
    await expect(prompt).toBeVisible()
    await page.waitForTimeout(400)
    await expect(prompt).toHaveCount(1)
    await expect(prompt).toBeVisible()
    await expect(dialog.getByLabel('Reason (optional)')).toHaveValue(REASON)
  })

  test('Back asks, and asks again after Keep, with the text intact', async ({ page }) => {
    await page.goto('/helixhr/')
    await pushRoute(page, '/leave')
    await page.getByRole('button', { name: 'Ask for leave' }).click()
    const dialog = page.getByRole('dialog')
    const reason = dialog.getByLabel('Reason (optional)')
    await reason.fill(REASON)
    const prompt = dialog.getByTestId('sheet-discard-prompt')

    for (let round = 0; round < 2; round++) {
      await page.goBack()
      await expect(prompt).toBeVisible()
      await expect(page).toHaveURL(/\/helixhr\/leave$/)
      await prompt.getByRole('button', { name: 'Keep editing' }).click()
      await expect(prompt).toHaveCount(0)
      await expect(reason).toHaveValue(REASON)
    }
    // A second Back while the prompt shows is Keep as well.
    await page.goBack()
    await expect(prompt).toBeVisible()
    await page.goBack()
    await expect(prompt).toHaveCount(0)
    await expect(dialog).toBeVisible()
  })

  test('Back closes a clean sheet and the page stays put', async ({ page }) => {
    await page.goto('/helixhr/')
    await pushRoute(page, '/leave')
    await page.getByRole('button', { name: 'Ask for leave' }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible()
    await page.goBack()
    await expect(dialog).toHaveCount(0)
    await expect(page).toHaveURL(/\/helixhr\/leave$/)
  })
})
