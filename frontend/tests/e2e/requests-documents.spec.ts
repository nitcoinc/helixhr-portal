import { test, expect, request, APIRequestContext, Page } from './fixtures'

// P2-U9 step 5: the upload policy checks the bytes, not only the name, so a
// fixture attachment has to be a real file. One page, produced once by pypdf.
const SAFE_PDF = Buffer.from(
  'JVBERi0xLjMKJeLjz9MKMSAwIG9iago8PAovUHJvZHVjZXIgKHB5cGRmKQo+PgplbmRvYmoKMiAwIG9iago8PAovVHlwZSAvUGFnZXMKL0NvdW50IDEKL0tpZHMgWyA0IDAgUiBdCj4+CmVuZG9iagozIDAgb2JqCjw8Ci9UeXBlIC9DYXRhbG9nCi9QYWdlcyAyIDAgUgo+PgplbmRvYmoKNCAwIG9iago8PAovVHlwZSAvUGFnZQovUmVzb3VyY2VzIDw8Cj4+Ci9NZWRpYUJveCBbIDAuMCAwLjAgNzIgNzIgXQovUGFyZW50IDIgMCBSCj4+CmVuZG9iagp4cmVmCjAgNQowMDAwMDAwMDAwIDY1NTM1IGYgCjAwMDAwMDAwMTUgMDAwMDAgbiAKMDAwMDAwMDA1NCAwMDAwMCBuIAowMDAwMDAwMTEzIDAwMDAwIG4gCjAwMDAwMDAxNjIgMDAwMDAgbiAKdHJhaWxlcgo8PAovU2l6ZSA1Ci9Sb290IDMgMCBSCi9JbmZvIDEgMCBSCj4+CnN0YXJ0eHJlZgoyNTQKJSVFT0YK',
  'base64',
)

// P2-U8. What the browser has to prove here is the *contract between two
// steps*: a request that commits, a file that may not, and one URL that both
// of them end up on.
//
// Ownership, the idempotency key's collision behaviour, company scope and the
// bounded page are asserted directly against the API in
// `helixhr/tests/test_hr_request.py`. What is left for a browser is what only
// a browser can be wrong about -- that the sheet states the rule, that a
// failed upload is told truthfully next to a Retry that targets the request
// that was made, that opening a reply clears it, and that a document link
// says where it goes before you follow it.

const SITE_HOST = process.env.SITE_HOST || 'test_site'
const PASSWORD = process.env.TEST_USER_PASSWORD || 'Helixhr-Test-Fixture-2026!'
const EMPLOYEE = 'employee@helixhr.test'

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

async function asItTeam(baseURL: string): Promise<APIRequestContext> {
  const api = await request.newContext({ baseURL, extraHTTPHeaders: { Host: SITE_HOST } })
  await api.post('/api/method/login', { form: { usr: 'it-team@helixhr.test', pwd: PASSWORD } })
  return api
}

/** One request, made the way the portal makes one: the session-scoped method
 * with its own operation key. Role Employee has no generic create on HR
 * Request any more, so there is no other way to seed one as the employee. */
async function seedRequest(
  employeeApi: APIRequestContext,
  subject: string,
  extra: Record<string, string> = {},
) {
  const created = await employeeApi.post('/api/method/helixhr.api.create_my_request', {
    data: {
      category: 'HR Letter',
      subject,
      details: 'Seeded by requests-documents.spec.ts',
      operation_key: crypto.randomUUID(),
      ...extra,
    },
  })
  expect(created.ok(), await created.text()).toBeTruthy()
  return (await created.json())?.message?.name as string
}

/** HR replying, through a real save so the controller stamps `replied_on` and
 * `helixhr.events.hr_request_on_update` writes the Notification Log the queue
 * reads (P2-KTD6). `hr_note` only, deliberately not also `status`: Frappe's
 * own "HelixHR Request Status Changed" fixture Notification's channel is
 * "System Notification", which core dispatches via
 * `frappe.desk.doctype.notification_log.notification_log.enqueue_create_notification`
 * -- a genuine background job (confirmed against frappe/email/doctype/
 * notification/notification.py), not something synchronous within this
 * save. Changing status in the same call used to also fire that job, which
 * lands at a real but non-deterministic delay (measured several hundred ms
 * on this bench) -- consistently landing *after* mark_my_request_read on
 * CI's timing, reopening the row this test had just confirmed cleared. That
 * is Frappe core's own async behaviour, not this app's code, and this test
 * is about the reply-notification path specifically (KTD6, synchronous, ours
 * to guarantee) -- so it only changes the one field that path actually
 * reacts to. */
async function hrReplies(api: APIRequestContext, name: string, note: string) {
  const response = await api.post('/api/method/frappe.client.set_value', {
    data: { doctype: 'HR Request', name, fieldname: 'hr_note', value: note },
  })
  expect(response.ok(), await response.text()).toBeTruthy()
}

async function removeRequest(api: APIRequestContext, name: string) {
  if (!name) return
  await api.post('/api/method/frappe.client.delete', { data: { doctype: 'HR Request', name } })
  // Deleting the newest request reverts its naming series, so the next one
  // reuses this name: drop its notifications too or they attach to it.
  const logs = await api.get('/api/method/frappe.client.get_list', {
    params: {
      doctype: 'Notification Log',
      filters: JSON.stringify({ document_type: 'HR Request', document_name: name }),
      limit_page_length: 0,
    },
  })
  for (const log of (await logs.json()).message || []) {
    await api.post('/api/method/frappe.client.delete', { data: { doctype: 'Notification Log', name: log.name } })
  }
}

async function seedDocumentLink(
  api: APIRequestContext,
  fields: { title: string; url: string; description?: string; company?: string; category?: string },
) {
  // `company: ''`, not omitted: an omitted Link field takes the site's
  // default Company, which turns a "for everyone" link into one company's
  // (the stray-default drift that once hid the handbook below).
  const created = await api.post('/api/method/frappe.client.insert', {
    data: { doc: JSON.stringify({ doctype: 'HelixHR Document Link', company: '', ...fields }) },
  })
  expect(created.ok(), await created.text()).toBeTruthy()
  return (await created.json())?.message?.name as string
}

async function removeDocumentLink(api: APIRequestContext, name: string) {
  if (!name) return
  await api.post('/api/method/frappe.client.delete', {
    data: { doctype: 'HelixHR Document Link', name },
  })
}

function detailPanel(page: Page) {
  return page.locator('[data-async-state^="request-detail"]')
}

test.describe('employee', () => {
  test.beforeEach(async ({}, testInfo) => {
    test.skip(testInfo.project.name !== 'employee', 'employee-only scenarios')
  })

  // ── The sheet: four explained tiles and the rule stated up front ──────
  test('the new-request sheet offers four explained categories and states the attachment rule', async ({
    page,
  }) => {
    await page.goto('/helixhr/requests')
    await expect(page).not.toHaveURL(/\/login/)
    await expect(page.getByRole('heading', { name: 'Requests' })).toBeVisible()

    await page.getByRole('button', { name: 'New request' }).click()
    const sheet = page.getByRole('dialog')
    await expect(sheet).toBeVisible()

    for (const [title, hint] of [
      ['HR Letter', 'Address, employment, visa'],
      ['Payroll', 'Payslip, tax, overtime'],
      ['IT / Asset', 'Laptop, access, badge'],
      ['Other', 'Anything HR can help with'],
    ]) {
      const tile = sheet.getByRole('radio', { name: new RegExp(`^${title}`) })
      await expect(tile).toBeAttached()
      await expect(tile).toHaveAccessibleDescription(hint)
    }

    // HR Letter is the resting choice, and it says so rather than looking so.
    await expect(sheet.getByRole('radio', { name: /^HR Letter/ })).toBeChecked()
    // Arrow keys move through the one-of-N group.
    await sheet.getByRole('radio', { name: /^HR Letter/ }).focus()
    await page.keyboard.press('ArrowDown')
    await expect(sheet.getByRole('radio', { name: /^HR Letter/ })).not.toBeChecked()
    await expect(sheet.getByRole('radio', { checked: true })).toHaveCount(1)
    await page.keyboard.press('ArrowUp')
    await expect(sheet.getByRole('radio', { name: /^HR Letter/ })).toBeChecked()
    await expect(sheet.getByRole('radiogroup', { name: /What is it about/ })).toHaveAttribute('aria-required', 'true')

    // The limits are on screen before the file picker is used, not after the
    // upload is refused.
    await expect(sheet).toContainText('PDF, PNG or JPEG image, or a Word or Excel document')
    await expect(sheet).toContainText('10')

    // Send stays reachable; without a subject it names the field instead.
    await sheet.getByRole('button', { name: 'Send to HR' }).click()
    const subject = sheet.getByRole('textbox', { name: 'Subject (required)' })
    await expect(subject).toHaveAttribute('aria-invalid', 'true')
    await expect(subject).toBeFocused()
    const message = sheet.getByText('Add a subject.')
    await expect(subject).toHaveAttribute('aria-describedby', (await message.getAttribute('id'))!)
    await subject.fill('Laptop')
    await expect(subject).toHaveAttribute('aria-invalid', 'false')
    await expect(message).toHaveCount(0)
    await subject.fill('')

    // IT / Asset goes to the IT Team, so the button says who receives it.
    await sheet.getByRole('radio', { name: /^IT \/ Asset/ }).check({ force: true })
    await expect(sheet.getByRole('button', { name: 'Send to IT' })).toBeEnabled()
    await expect(sheet.getByRole('button', { name: 'Send to HR' })).toHaveCount(0)
  })

  // ── U6 / R13: a category chip in the URL reproduces the view ─────────
  test('a URL-encoded category filters the list and the chip counts it', async ({
    page,
    baseURL,
  }) => {
    const api = await admin(baseURL!)
    const employeeApi = await asEmployee(baseURL!)
    const stamp = Date.now()
    const names: string[] = []

    try {
      // Long enough to wrap at 360px, for the EP-01 overlap check below.
      names.push(
        await seedRequest(
          employeeApi,
          `U6 asset ${stamp} with a subject long enough to wrap onto two lines`,
          { category: 'IT / Asset' },
        ),
      )
      names.push(await seedRequest(employeeApi, `U6 letter ${stamp}`))

      // P5-KTD2: the category's name is the record name, slash and all.
      await page.goto(`/helixhr/requests?type=${encodeURIComponent('IT / Asset')}`)
      const chips = page.getByRole('group', { name: 'Filter requests by category' })
      const chip = chips.getByRole('button', { name: /^IT \/ Asset \(\d+\)$/ })
      await expect(chip).toHaveAttribute('aria-pressed', 'true')

      const rows = page.locator('[data-testid="request-row"]')
      await expect(rows.filter({ hasText: `U6 asset ${stamp}` })).toHaveCount(1)
      await expect(rows.filter({ hasText: `U6 letter ${stamp}` })).toHaveCount(0)
      // Per-group paging: each group is its own page, and together the
      // groups count every request the chip counts.
      const count = Number((await chip.innerText()).match(/(\d+)$/)![1])
      const listed = await employeeApi.get('/api/method/helixhr.api.get_my_requests', {
        params: { category: 'IT / Asset' },
      })
      const groups = Object.values((await listed.json())?.message?.groups || {}) as {
        rows: unknown[]
        total: number
      }[]
      expect(groups.reduce((sum, group) => sum + group.total, 0)).toBe(count)
      await expect(rows).toHaveCount(groups.reduce((sum, group) => sum + group.rows.length, 0))

      // ED-02 / EP-15: the list badge names the team, as the detail does.
      const asset = rows.filter({ hasText: `U6 asset ${stamp}` })
      await expect(asset).toContainText('Sent to IT')

      // EP-01: a wrapped subject ends above its meta line, not on top of it.
      await page.setViewportSize({ width: 360, height: 800 })
      const title = asset.getByRole('link')
      const meta = asset.locator('p.text-sm').first()
      await expect
        .poll(async () => {
          const [t, m] = [await title.boundingBox(), await meta.boundingBox()]
          return t && m ? { wraps: t.height > 30, clear: t.y + t.height <= m.y + 0.5 } : null
        })
        .toEqual({ wraps: true, clear: true })
      // EP-19 / U15: the chips stay one line on a phone and scroll inside
      // their own row rather than wrapping onto a second.
      await expect
        .poll(() =>
          chips.evaluate(
            (row) => new Set([...row.children].map((child) => (child as HTMLElement).offsetTop)).size,
          ),
        )
        .toBe(1)
      await page.setViewportSize({ width: 1280, height: 720 })

      await chips.getByRole('button', { name: 'All', exact: true }).click()
      await expect(page).not.toHaveURL(/type=/)
      await expect(rows.filter({ hasText: `U6 letter ${stamp}` })).toHaveCount(1)
      await expect(rows.filter({ hasText: `U6 letter ${stamp}` })).toContainText('Sent to HR')
    } finally {
      for (const name of names) await removeRequest(api, name)
      await employeeApi.dispose()
      await api.dispose()
    }
  })

  // ── Sending, and landing on the record that was made ──────────────────
  test('sending a request opens that request, with its timeline', async ({ page, baseURL }) => {
    const api = await admin(baseURL!)
    const subject = `P2-U8 send ${Date.now()}`
    let name = ''

    try {
      await page.goto('/helixhr/requests')
      await page.getByRole('button', { name: 'New request' }).click()
      const sheet = page.getByRole('dialog')
      await sheet.getByLabel('Subject').fill(subject)
      await sheet.getByLabel('Details').fill('Needed for a new bank account.')
      await sheet.getByRole('button', { name: 'Send to HR' }).click()

      // The URL is the record (P2-R12, KTD5), and it survives a reload.
      await expect(page).toHaveURL(/\/requests\/[^/]+$/)
      name = page.url().split('/').pop()!

      const detail = detailPanel(page)
      await expect(detail).toContainText(subject)
      await expect(detail).toContainText('Needed for a new bank account.')
      // Plan 2026-10-16-001 U7: the timeline is folded into the thread's milestones.
      await expect(detail.getByTestId('thread-milestone').first()).toContainText('Sent')

      await page.reload()
      await expect(detailPanel(page)).toContainText(subject)
    } finally {
      await removeRequest(api, name)
      await api.dispose()
    }
  })

  // ── Scenario 1/AE7, in the browser: the request stands, the file didn't ─
  test('a failed upload keeps the request and retries the file against it', async ({
    page,
    baseURL,
  }) => {
    const api = await admin(baseURL!)
    const subject = `P2-U8 partial ${Date.now()}`
    let name = ''

    // Fail the *attachment* call once and only once. The create call is
    // untouched, which is exactly the state P2-R18 is about: a committed
    // request whose file did not make it.
    let failuresLeft = 1
    await page.route('**/api/method/helixhr.api.attach_to_my_request', async (route) => {
      if (failuresLeft > 0) {
        failuresLeft -= 1
        await route.fulfill({ status: 500, contentType: 'application/json', body: '{}' })
        return
      }
      await route.fallback()
    })

    try {
      await page.goto('/helixhr/requests')
      await page.getByRole('button', { name: 'New request' }).click()
      const sheet = page.getByRole('dialog')
      await sheet.getByLabel('Subject').fill(subject)
      await sheet.locator('input[type="file"]').setInputFiles({
        name: 'bank-form.pdf',
        mimeType: 'application/pdf',
        buffer: SAFE_PDF,
      })
      await sheet.getByRole('button', { name: 'Send to HR' }).click()

      await expect(page).toHaveURL(/\/requests\/[^/]+$/)
      name = page.url().split('/').pop()!

      // The truth, on the record it is about: the request was sent, the file
      // was not, and nothing here says the request failed.
      const failure = page.locator('[data-testid="upload-failed"]')
      await expect(failure).toContainText('bank-form.pdf didn’t upload')
      await expect(failure).toContainText('Your request was sent; only the file failed.')

      // And the request really exists, once.
      const stored = await api.get(
        '/api/method/frappe.client.get_count?doctype=HR%20Request&filters=' +
          encodeURIComponent(JSON.stringify({ subject })),
      )
      expect((await stored.json())?.message).toBe(1)

      // Retry sends the same bytes to the same request.
      await failure.getByRole('button', { name: 'Retry upload' }).click()
      await expect(page.locator('[data-testid="upload-failed"]')).toHaveCount(0)
      await expect(detailPanel(page).getByRole('link', { name: /bank-form\.pdf/ })).toBeVisible()

      const files = await api.get(
        '/api/method/frappe.client.get_count?doctype=File&filters=' +
          encodeURIComponent(
            JSON.stringify({ attached_to_doctype: 'HR Request', attached_to_name: name }),
          ),
      )
      expect((await files.json())?.message, 'the file must be attached exactly once').toBe(1)
    } finally {
      await removeRequest(api, name)
      await api.dispose()
    }
  })

  // ── Scenario 6: the notification lands on the request and stops asking ─
  test('an HR reply notification opens that request and clears itself', async ({
    page,
    baseURL,
  }) => {
    const api = await admin(baseURL!)
    const employeeApi = await asEmployee(baseURL!)
    const subject = `P2-U8 reply ${Date.now()}`
    let name = ''

    try {
      name = await seedRequest(employeeApi, subject)
      await hrReplies(api, name, 'Attached the signed letter.')

      // The reply is an obligation on the list before it is read.
      await page.goto('/helixhr/requests')
      const row = page.locator('[data-testid="request-row"]', { hasText: subject })
      await expect(row).toHaveAttribute('data-unread', '1')
      await expect(page.getByRole('heading', { name: 'Needs you' })).toBeVisible()

      // Opening the request is reading the reply: the detail clears the
      // obligation and says so, on the reply it is about.
      await row.getByRole('link', { name: subject }).click()
      await expect(page).toHaveURL(new RegExp(`/requests/${name}$`))
      const detail = detailPanel(page)
      await expect(detail).toContainText('Attached the signed letter.')
      await expect(detail.locator('[data-testid="marked-as-read"]')).toBeVisible()

      // Cleared for good, not just on this render.
      await page.goto('/helixhr/requests')
      await expect(
        page.locator('[data-testid="request-row"]', { hasText: subject }),
      ).toHaveAttribute('data-unread', '0')

      // And the notification itself lands on that record rather than the
      // list, whichever way round the two are read (P2-R12).
      await page.goto('/helixhr/notifications')
      await page.locator('[data-testid="notification-row"]', { hasText: subject }).first().click()
      await expect(page).toHaveURL(new RegExp(`/requests/${name}$`))
      await expect(detailPanel(page)).toContainText(subject)
    } finally {
      await removeRequest(api, name)
      await employeeApi.dispose()
      await api.dispose()
    }
  })

  // ── Plan 2026-10-17-001 KTD12: an update is not an ask ────────────────
  test('an unread Done with no message from the team sits under Closed with a dot', async ({
    page,
    baseURL,
  }) => {
    const api = await admin(baseURL!)
    const employeeApi = await asEmployee(baseURL!)
    const itApi = await asItTeam(baseURL!)
    const subject = `U8 done ${Date.now()}`
    let name = ''

    try {
      name = await seedRequest(employeeApi, subject, { category: 'IT / Asset' })
      for (const action of ['Pick up', 'Done']) {
        const detail = await itApi.post('/api/method/helixhr.api.get_approval_detail', {
          data: { kind: 'request', name },
        })
        const token = (await detail.json())?.message
        const acted = await itApi.post('/api/method/helixhr.api.act_on_approval', {
          data: {
            doctype: 'HR Request',
            name,
            action,
            expected_modified: token.modified,
            expected_state: token.state,
          },
        })
        expect(acted.ok(), await acted.text()).toBeTruthy()
      }

      await page.goto('/helixhr/requests')
      // ED-19: the subject search finds it whatever else the list holds.
      await page.getByTestId('request-search').fill(subject)
      const row = page.locator('[data-testid="request-row"]', { hasText: subject })
      await expect(row).toHaveCount(1, { timeout: 10000 })
      await expect(row).toHaveAttribute('data-unread', '1')
      await expect(row.getByTestId('unread-dot')).toBeVisible()
      await expect(page.getByRole('region', { name: 'Closed' }).locator('[data-testid="request-row"]', { hasText: subject })).toHaveCount(1)
      await expect(page.getByRole('region', { name: 'Needs you' })).toHaveCount(0)
    } finally {
      await removeRequest(api, name)
      await itApi.dispose()
      await employeeApi.dispose()
      await api.dispose()
    }
  })

  // ── Per-group paging: each group answers for itself ─────────────────
  test('Closed pages on its own, Open stays put, and Needs you holds what is owed', async ({
    page,
    baseURL,
  }) => {
    const api = await admin(baseURL!)
    const employeeApi = await asEmployee(baseURL!)
    const stamp = Date.now()
    const names: string[] = []

    try {
      // More closed requests than one page, sent and closed long ago
      // (idempotent), plus one open request and one with an unread reply.
      const seeded = await api.post('/api/method/helixhr.tests.utils.seed_my_requests_paging')
      expect(seeded.ok(), await seeded.text()).toBeTruthy()
      names.push(await seedRequest(employeeApi, `Paging open ${stamp}`))
      const owed = await seedRequest(employeeApi, `Paging owed ${stamp}`)
      names.push(owed)
      await hrReplies(api, owed, 'Which month is it for?')

      const listed = await employeeApi.get('/api/method/helixhr.api.get_my_requests')
      const closedTotal = (await listed.json())?.message?.groups?.closed?.total as number
      expect(closedTotal).toBeGreaterThan(20)

      await page.goto('/helixhr/requests')
      const needsYou = page.getByRole('region', { name: 'Needs you' })
      await expect(needsYou.locator('[data-testid="request-row"]', { hasText: `Paging owed ${stamp}` })).toHaveCount(1)

      const open = page.getByRole('region', { name: 'Open' })
      const openRows = open.locator('[data-testid="request-row"]')
      await expect(openRows.filter({ hasText: `Paging open ${stamp}` })).toHaveCount(1)
      const openBefore = await openRows.allInnerTexts()

      const closed = page.getByRole('region', { name: 'Closed' })
      const closedRows = closed.locator('[data-testid="request-row"]')
      await expect(closedRows).toHaveCount(20)
      const more = closed.getByTestId('show-more-closed')
      await expect(more).toHaveText(`Show ${Math.min(closedTotal - 20, 20)} more closed requests`)
      // A 44px target, like every other control in the list.
      expect((await more.boundingBox())!.height).toBeGreaterThanOrEqual(44)

      await more.click()
      await expect(closedRows).toHaveCount(Math.min(closedTotal, 40))
      // Focus lands on the first row the click revealed, not on <body>.
      await expect(closedRows.nth(20).getByRole('link')).toBeFocused()
      // Only Closed grew.
      expect(await openRows.allInnerTexts()).toEqual(openBefore)
      await expect(needsYou.locator('[data-testid="request-row"]', { hasText: `Paging owed ${stamp}` })).toHaveCount(1)
    } finally {
      for (const name of names) await removeRequest(api, name)
      await employeeApi.dispose()
      await api.dispose()
    }
  })

  // ── Documents: tabs, buckets, search, and where a link is about to send you ─
  test('documents are grouped, searchable, and say where each link goes', async ({
    page,
    baseURL,
  }) => {
    const api = await admin(baseURL!)
    const stamp = Date.now()
    const everyone = `P2-U8 handbook ${stamp}`
    const mine = `P2-U8 holiday list ${stamp}`
    let everyoneName = ''
    let mineName = ''

    try {
      const company = await api.get(
        '/api/method/frappe.client.get_value?doctype=Employee&filters=' +
          encodeURIComponent(JSON.stringify({ user_id: EMPLOYEE })) +
          '&fieldname=company',
      )
      const companyName = (await company.json())?.message?.company

      everyoneName = await seedDocumentLink(api, {
        title: everyone,
        url: 'https://example.com/policies/handbook.pdf',
        description: 'Working hours, conduct, benefits',
        category: 'General',
      })
      mineName = await seedDocumentLink(api, {
        title: mine,
        url: 'https://intranet.example.com/holidays',
        description: 'Public and company holidays',
        company: companyName,
        category: 'General',
      })

      await page.goto('/helixhr/documents?tab=general')
      await expect(page.getByRole('heading', { name: 'Documents' })).toBeVisible()
      await expect(page.getByRole('tab', { name: /^General \(\d+\)$/ })).toHaveAttribute(
        'aria-selected',
        'true',
      )

      // Dated today by default, so both sit in the "Today" bucket, and each
      // says in words which scope (P2-R19) it belongs to.
      await expect(page.getByRole('heading', { name: 'Today' })).toBeVisible()
      const handbook = page.getByRole('link', { name: new RegExp(everyone) })
      await expect(handbook).toContainText('example.com')
      await expect(handbook).toContainText('PDF')
      await expect(handbook).toContainText('For everyone')
      await expect(handbook).toHaveAttribute('target', '_blank')
      await expect(handbook).toHaveAttribute('rel', /noopener/)
      const holidays = page.getByRole('link', { name: new RegExp(mine) })
      await expect(holidays).toContainText('intranet.example.com')
      await expect(holidays).toContainText('Your company')

      // Search narrows the list, and a search that matches nothing is not
      // the empty catalogue (P2-R2).
      await page.getByLabel('Search').fill('holiday')
      await expect(holidays).toBeVisible()
      await expect(handbook).toHaveCount(0)

      await page.getByLabel('Search').fill('nothing matches this at all')
      await expect(page.locator('[data-testid="documents-no-match"]')).toContainText('Ask HR')
      await expect(page.locator('[data-async-state="documents:empty"]')).toHaveCount(0)
      // A plain employee gets no publishing controls.
      await expect(page.getByTestId('documents-upload')).toHaveCount(0)
    } finally {
      await removeDocumentLink(api, everyoneName)
      await removeDocumentLink(api, mineName)
      await api.dispose()
    }
  })

  // Plan 2026-10-17-001 U10 (ED-07, EP-16): no `?tab` opens the first tab
  // with something in it, and an empty tab names the next action.
  test('with nothing important and one general document, Documents opens on General', async ({
    page,
  }) => {
    await page.route('**/api/method/helixhr.api.get_my_documents*', (route) =>
      route.fulfill({
        contentType: 'application/json',
        body: JSON.stringify({
          message: [
            {
              name: 'DOC-U10',
              title: 'U10 handbook',
              description: '',
              url: 'https://example.com/handbook.pdf',
              file: null,
              category: 'General',
              company: null,
              published_on: '2026-10-01',
            },
          ],
        }),
      }),
    )

    await page.goto('/helixhr/documents')
    await expect(page.getByRole('tab', { name: /^General \(1\)$/ })).toHaveAttribute('aria-selected', 'true')
    await expect(page.getByRole('link', { name: /U10 handbook/ })).toBeVisible()

    // Picking Important on purpose keeps it, and its empty state says what to do.
    await page.getByRole('tab', { name: /^Important \(0\)$/ }).click()
    await expect(page).toHaveURL(/tab=important/)
    const empty = page.getByTestId('documents-important-empty')
    await expect(empty).toContainText('Nothing marked important.')
    await expect(empty.getByRole('link', { name: 'ask HR' })).toBeVisible()
    await empty.getByRole('button', { name: 'Browse General' }).click()
    await expect(page.getByRole('tab', { name: /^General \(1\)$/ })).toHaveAttribute('aria-selected', 'true')
  })

  // ── AE2, at the routes a browser can actually reach ───────────────────
  test('forged company filters and generic routes cannot widen Documents', async ({ baseURL }) => {
    const api = await admin(baseURL!)
    const employeeApi = await asEmployee(baseURL!)
    const stamp = Date.now()
    let otherName = ''

    try {
      // A link belonging to a company this employee is not in.
      const other = await api.post('/api/method/frappe.client.insert', {
        data: {
          doc: JSON.stringify({
            doctype: 'Company',
            company_name: `P2-U8 Other ${stamp}`,
            abbr: `PU${stamp % 10000}`,
            default_currency: 'USD',
            country: 'United States',
          }),
        },
      })
      const otherCompany = (await other.json())?.message?.name
      otherName = await seedDocumentLink(api, {
        title: `P2-U8 other office policy ${stamp}`,
        url: 'https://example.com/other',
        company: otherCompany,
      })

      // The portal method, the generic list with a forged filter, and the
      // REST resource route all answer the same way.
      const viaPortal = await employeeApi.get('/api/method/helixhr.api.get_my_documents')
      const portalNames = ((await viaPortal.json())?.message || []).map(
        (row: { name: string }) => row.name,
      )
      expect(portalNames).not.toContain(otherName)

      const forged = await employeeApi.get(
        '/api/method/frappe.client.get_list?doctype=HelixHR%20Document%20Link&filters=' +
          encodeURIComponent(JSON.stringify({ company: otherCompany })) +
          '&fields=' +
          encodeURIComponent(JSON.stringify(['name'])) +
          '&limit_page_length=0',
      )
      expect(((await forged.json())?.message || []).length).toBe(0)

      const resource = await employeeApi.get(
        `/api/resource/HelixHR Document Link/${encodeURIComponent(otherName)}`,
      )
      expect(resource.status(), 'the REST resource route must refuse it too').toBe(403)

      // And an unsafe link cannot exist to be rendered in the first place.
      const unsafe = await api.post('/api/method/frappe.client.insert', {
        data: {
          doc: JSON.stringify({
            doctype: 'HelixHR Document Link',
            title: `P2-U8 unsafe ${stamp}`,
            url: 'javascript:alert(1)',
          }),
        },
      })
      expect(unsafe.ok(), 'a javascript: URL must be refused').toBeFalsy()
    } finally {
      await removeDocumentLink(api, otherName)
      await employeeApi.dispose()
      await api.dispose()
    }
  })

  // ── Plan 2026-10-04-002 U4: a plain employee has no workspace tabs ──
  test('a plain employee sees no tab bar on /requests', async ({ page }) => {
    // R6: the tab bar only exists for a holder of a routed role. There is
    // nothing to switch to for the person the requests are about.
    await page.goto('/helixhr/requests')
    await expect(page.getByTestId('requests-tabs')).toHaveCount(0)
    await expect(page.locator('[data-async-state^="requests-list"]')).toBeVisible()
  })

  // ── Plan 2026-10-04-002 U2: the timeline names the real picker ────────
  test('an IT request picked up by the IT identity names the picker', async ({
    page,
    baseURL,
  }) => {
    const api = await admin(baseURL!)
    const employeeApi = await asEmployee(baseURL!)
    const itApi = await asItTeam(baseURL!)
    const subject = `U2 pickup ${Date.now()}`
    let name = ''

    try {
      name = await seedRequest(employeeApi, subject, { category: 'IT / Asset' })

      // The IT identity picks the request up through the same act the
      // Approvals queue uses, so the stamp is a real one.
      const state = await itApi.get(
        '/api/method/frappe.client.get_value?doctype=HR%20Request' +
          `&filters=${encodeURIComponent(JSON.stringify({ name }))}` +
          '&fieldname=' +
          encodeURIComponent(JSON.stringify(['modified', 'status'])),
      )
      const token = (await state.json())?.message
      const picked = await itApi.post('/api/method/helixhr.api.act_on_approval', {
        data: {
          doctype: 'HR Request',
          name,
          action: 'Pick up',
          expected_modified: token.modified,
          expected_state: token.status,
        },
      })
      expect(picked.ok(), await picked.text()).toBeTruthy()

      const fullname = (
        await (
          await api.get(
            '/api/method/frappe.client.get_value?doctype=User' +
              `&filters=${encodeURIComponent(JSON.stringify({ name: 'it-team@helixhr.test' }))}` +
              '&fieldname=full_name',
          )
        ).json()
      )?.message?.full_name

      // The employee's thread milestone names who picked it up -- not a
      // fixed team name (plan 2026-10-16-001 R10: "Assigned to {name}").
      await page.goto(`/helixhr/requests/${name}`)
      await expect(page.getByTestId('thread-milestone').filter({ hasText: 'Assigned to' })).toContainText(
        `Assigned to ${fullname}`,
      )
    } finally {
      await removeRequest(api, name)
      await itApi.dispose()
      await employeeApi.dispose()
      await api.dispose()
    }
  })
})

// The `hr` Playwright project only runs the HR-screen specs, so this one
// runs in the employee project and signs HR in as a second context.
test.describe('documents publishing', () => {
  test.beforeEach(async ({}, testInfo) => {
    test.skip(testInfo.project.name !== 'employee', 'runs once, as employee plus an HR context')
  })

  test('an empty link is marked on its field, clears when typed, and a double press saves once', async ({
    browser,
  }) => {
    const hrContext = await browser.newContext({ storageState: 'tests/.auth/hr.json' })
    try {
      const hr = await hrContext.newPage()
      let saves = 0
      await hr.route('**/api/method/helixhr.api.save_document_link', async (route) => {
        saves += 1
        await new Promise((resolve) => setTimeout(resolve, 600))
        await route.fulfill({ json: { message: { name: 'stub' } } })
      })
      await hr.goto('/helixhr/documents')
      await hr.getByTestId('documents-upload').click()
      const editor = hr.getByTestId('document-editor')
      await editor.getByLabel('Title').fill('Link without a URL')
      await editor.getByLabel('Link to a web page').check()
      const submit = editor.getByRole('button', { name: 'Upload', exact: true })
      await submit.click()

      const url = editor.getByRole('textbox', { name: 'Link (required)' })
      await expect(url).toHaveAttribute('aria-invalid', 'true')
      await expect(url).toBeFocused()
      const message = editor.getByText('Add the link, starting with https://.')
      await expect(message).toBeVisible()
      await expect(url).toHaveAttribute('aria-describedby', (await message.getAttribute('id'))!)
      expect(saves).toBe(0)

      await url.fill('https://example.com/handbook')
      await expect(url).toHaveAttribute('aria-invalid', 'false')
      await expect(message).toHaveCount(0)

      // In flight the button stays focusable, says so, and a second press
      // sends nothing.
      await submit.click()
      const busy = editor.getByRole('button', { name: 'Saving…' })
      await expect(busy).toHaveAttribute('aria-busy', 'true')
      await expect(busy).toHaveAttribute('aria-disabled', 'true')
      await expect(busy).toBeFocused()
      await busy.click({ force: true })
      await expect(editor).toBeHidden()
      expect(saves).toBe(1)
    } finally {
      await hrContext.close()
    }
  })

  test('HR uploads a PDF to Important and an employee opens it from the right bucket', async ({
    page,
    browser,
    baseURL,
  }) => {
    const api = await admin(baseURL!)
    const title = `Docs upload ${Date.now()}`
    const hrContext = await browser.newContext({ storageState: 'tests/.auth/hr.json' })
    try {
      const hr = await hrContext.newPage()
      await hr.goto('/helixhr/documents')
      await hr.getByTestId('documents-upload').click()
      const editor = hr.getByTestId('document-editor')
      await editor.getByLabel('Title').fill(title)
      // The editor's category follows the tab the page opened on (U10: the
      // first non-empty one), so choose Important rather than assume it.
      await editor.getByLabel('Category').selectOption('Important')
      await expect(editor.getByLabel('Category')).toHaveValue('Important')
      // Category and Date share a row: same top, same height.
      const category = (await editor.getByLabel('Category').boundingBox())!
      const date = (await editor.getByLabel('Date', { exact: true }).boundingBox())!
      expect(Math.abs(category.y - date.y)).toBeLessThanOrEqual(1)
      expect(Math.abs(category.height - date.height)).toBeLessThanOrEqual(1)
      await editor.getByLabel('File', { exact: true }).setInputFiles({
        name: 'policy.pdf',
        mimeType: 'application/pdf',
        buffer: SAFE_PDF,
      })
      await editor.getByRole('button', { name: 'Upload', exact: true }).click()
      await expect(editor).toBeHidden()
      await expect(hr.getByRole('link', { name: new RegExp(title) })).toBeVisible()
      // Every row has Edit and Delete; each says which document it acts on.
      await expect(hr.getByRole('button', { name: `Edit ${title}` })).toHaveCount(1)
      await expect(hr.getByRole('button', { name: `Delete ${title}` })).toHaveCount(1)

      await page.goto('/helixhr/documents')
      await expect(page.getByRole('tab', { name: /^Important \(\d+\)$/ })).toHaveAttribute(
        'aria-selected',
        'true',
      )
      const link = page.getByRole('region', { name: 'Today' }).getByRole('link', { name: new RegExp(title) })
      await expect(link).toContainText('File · PDF')
      await expect(page.getByTestId('documents-upload')).toHaveCount(0)

      // The file is private: the employee's own session downloads it.
      const href = (await link.getAttribute('href'))!
      expect(href).toMatch(/^\/private\/files\//)
      const download = await page.request.get(href)
      expect(download.status()).toBe(200)
      expect((await download.body()).subarray(0, 5).toString()).toBe('%PDF-')
    } finally {
      await hrContext.close()
      const found = await api.get('/api/method/frappe.client.get_list', {
        params: {
          doctype: 'HelixHR Document Link',
          filters: JSON.stringify({ title }),
          limit_page_length: 0,
        },
      })
      for (const row of (await found.json()).message || []) {
        await api.post('/api/method/helixhr.api.delete_document_link', { data: { name: row.name } })
      }
      await api.dispose()
    }
  })
})
