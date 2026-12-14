import { test, expect, request, Browser, APIRequestContext, Page } from './fixtures'

// P2-U6. Weekly entry, the copy actions, history, and the duplicate-action
// protection -- everything the employee does *before* a manager sees the
// week. The employee/manager cycle stays in timesheet-approval.spec.ts.
//
// Every test works on a week ten weeks in the past, addressed by its Monday
// through `/timesheet/:weekStart`. Nothing here touches "this week", which
// timesheet-approval.spec.ts submits and which the dashboard specs read.

const SITE_HOST = process.env.SITE_HOST || 'test_site'
const BASE_URL = process.env.BASE_URL || 'http://localhost:8080'
const PROJECT_NAME = 'Timesheet Entry Spec Project'
const PHONE = { width: 390, height: 844 }

function isoDate(date: Date) {
  return date.toISOString().slice(0, 10)
}

/** The Monday of the week `weeksBack` before today, in UTC throughout so the
 * host's own timezone cannot move which week the spec is about. */
function mondayWeeksBack(weeksBack: number) {
  const now = new Date()
  const date = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()))
  date.setUTCDate(date.getUTCDate() - ((date.getUTCDay() + 6) % 7) - weeksBack * 7)
  return isoDate(date)
}

const SOURCE_WEEK = mondayWeeksBack(11)
const TARGET_WEEK = mondayWeeksBack(10)

async function admin(): Promise<APIRequestContext> {
  const api = await request.newContext({
    baseURL: BASE_URL,
    extraHTTPHeaders: { Host: SITE_HOST },
  })
  await api.post('/api/method/login', { form: { usr: 'Administrator', pwd: 'admin' } })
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

/** A Project this employee may book time on, plus a clean slate for the two
 * weeks the spec writes to -- a leftover draft from a previous run would
 * otherwise make "copy into an empty week" untestable. */
async function setUp() {
  const api = await admin()

  let projectName = await getValue(api, 'Project', { project_name: PROJECT_NAME }, 'name')
  if (!projectName) {
    const company = await getValue(
      api,
      'Employee',
      { user_id: 'employee@helixhr.test' },
      'company',
    )
    const created = await api.post('/api/method/frappe.client.insert', {
      data: {
        doc: JSON.stringify({
          doctype: 'Project',
          project_name: PROJECT_NAME,
          status: 'Open',
          company,
          // Billable (P7-U6, KTD2): a fixed project-level flag this spec
          // never toggles, so the grid's non-interactive indicator has
          // something to show.
          helixhr_is_billable: 1,
        }),
      },
    })
    projectName = (await created.json()).message.name
  } else {
    // A run against a site that already has this project from before U6
    // shipped still needs the flag set -- insert only runs once.
    await api.post('/api/method/frappe.client.set_value', {
      form: {
        doctype: 'Project',
        name: projectName,
        fieldname: 'helixhr_is_billable',
        value: '1',
      },
    })
  }

  const permission = await getValue(
    api,
    'User Permission',
    { user: 'employee@helixhr.test', allow: 'Project', for_value: projectName },
    'name',
  )
  if (!permission) {
    await api.post('/api/method/frappe.client.insert', {
      data: {
        doc: JSON.stringify({
          doctype: 'User Permission',
          user: 'employee@helixhr.test',
          allow: 'Project',
          for_value: projectName,
        }),
      },
    })
  }

  await api.dispose()
  await clearSpecWeeks()
}

/**
 * The two weeks this spec owns, emptied. Run before the first test so
 * "copy into an empty week" is testable, and again after the last one so
 * the week this spec sends does not sit in the manager's queue while
 * timesheet-approval.spec.ts is counting it.
 */
async function clearSpecWeeks() {
  const api = await admin()
  const employee = await getValue(api, 'Employee', { user_id: 'employee@helixhr.test' }, 'name')
  const existing = await api.get(
    '/api/method/frappe.client.get_list?doctype=Timesheet&filters=' +
      encodeURIComponent(
        JSON.stringify({
          employee,
          start_date: ['between', [SOURCE_WEEK, addDays(TARGET_WEEK, 6)]],
        }),
      ) +
      '&fields=' +
      encodeURIComponent(JSON.stringify(['name', 'docstatus'])) +
      '&limit_page_length=0',
  )
  for (const row of (await existing.json())?.message || []) {
    if (row.docstatus === 1) {
      await api.post('/api/method/frappe.client.cancel', {
        form: { doctype: 'Timesheet', name: row.name },
      })
    }
    await api.post('/api/method/frappe.client.delete', {
      form: { doctype: 'Timesheet', name: row.name },
    })
  }
  await api.dispose()
}

function addDays(iso: string, days: number) {
  const date = new Date(`${iso}T00:00:00Z`)
  date.setUTCDate(date.getUTCDate() + days)
  return isoDate(date)
}

async function phone(browser: Browser) {
  const context = await browser.newContext({
    storageState: 'tests/.auth/employee.json',
    viewport: PHONE,
    hasTouch: true,
    isMobile: true,
  })
  return context
}

// Serial: the second test opens the week the first one filed. One employee
// has one timesheet per week (KTD10), so these cannot be independent without
// each one owning its own week and re-seeding it.
test.describe.serial('timesheet entry', () => {
  // These drive the employee identity only; running them again as the
  // manager project would re-enter the same week as somebody who does not
  // own it.
  test.beforeEach(({}, testInfo) => {
    test.skip(testInfo.project.name !== 'employee', 'runs once, as the employee')
  })

  test.afterAll(async () => {
    await clearSpecWeeks()
  })

  test('a week is entered day by day on a phone, saved, and copied forward', async ({
    browser,
  }: {
    browser: Browser
  }) => {
    test.setTimeout(90000)
    await setUp()

    const context = await phone(browser)
    const page = await context.newPage()

    // --- the source week: one line on its Monday -------------------------
    await page.goto(`/helixhr/timesheet/${SOURCE_WEEK}`)
    await expect(page.getByRole('heading', { name: 'Timesheet' })).toBeVisible()
    // The day picker opens on the week's Monday when today is elsewhere.
    await expect(page.getByRole('tab', { selected: true })).toHaveAttribute(
      'aria-label',
      /^Mon /,
    )

    // Scoped to the phone layout: both layouts are in the DOM at every
    // width, and only one of them is displayed.
    const dayList = page.getByTestId('week-days')
    await dayList.getByRole('button', { name: /Add time to Mon/ }).click()
    await dayList.getByLabel(/^Project, row/).selectOption({ label: PROJECT_NAME })
    const hours = dayList.getByLabel(new RegExp(`^Hours on ${PROJECT_NAME}$`))
    await hours.fill('4')
    await hours.blur()

    // P7-U6, KTD2: PROJECT_NAME is billable (setUp marks it so). The grid
    // shows this as information only -- a badge, never a control the
    // employee can flip.
    const billableBadge = dayList.getByText('Billable', { exact: true })
    await expect(billableBadge).toBeVisible()
    await expect(page.getByRole('checkbox', { name: /billable/i })).toHaveCount(0)
    await expect(page.getByRole('button', { name: /billable/i })).toHaveCount(0)

    // Per-day and weekly totals, and the 0.25 stepper.
    await expect(page.getByText('4 of 40 hours this week')).toBeVisible()
    await dayList.getByRole('button', { name: `More time on ${PROJECT_NAME}` }).click()
    await expect(hours).toHaveValue('4.25')

    await expect(page.getByText('Unsaved changes')).toBeVisible()
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(page.getByText('Saved just now')).toBeVisible({ timeout: 10000 })

    // --- the target week: copy last week --------------------------------
    await page.goto(`/helixhr/timesheet/${TARGET_WEEK}`)
    await expect(page.getByText('0 of 40 hours this week')).toBeVisible()

    await page.getByRole('button', { name: 'Copy last week' }).click()
    await expect(page.getByText('4.25 of 40 hours this week')).toBeVisible({ timeout: 10000 })

    // A second copy would overwrite rows that are already there, so it asks.
    await page.getByRole('button', { name: 'Copy last week' }).click()
    const confirm = page.getByRole('dialog')
    await expect(confirm.getByText('Replace this week?')).toBeVisible()
    await confirm.getByRole('button', { name: "Keep what's here" }).click()
    await expect(page.getByText('4.25 of 40 hours this week')).toBeVisible()

    // --- send it, twice ---------------------------------------------------
    // A double tap must produce one transition, not two: the button is
    // disabled while in flight and `submit_my_week` refuses the second
    // request's stale `modified` behind it (P2-U6 scenario 7).
    await page.getByRole('button', { name: 'Submit week' }).dblclick()
    await expect(page.locator('[data-status="Pending Approval"]:visible')).toBeVisible({ timeout: 15000 })

    const api = await admin()
    const employee = await getValue(api, 'Employee', { user_id: 'employee@helixhr.test' }, 'name')
    const sheets = await api.get(
      '/api/method/frappe.client.get_list?doctype=Timesheet&filters=' +
        encodeURIComponent(
          JSON.stringify({ employee, start_date: TARGET_WEEK, docstatus: ['!=', 2] }),
        ) +
        '&fields=' +
        encodeURIComponent(JSON.stringify(['name', 'workflow_state'])) +
        '&limit_page_length=0',
    )
    const rows = (await sheets.json())?.message || []
    expect(rows).toHaveLength(1)
    expect(rows[0].workflow_state).toBe('Pending Approval')
    await api.dispose()

    // A week that is waiting on somebody else is read-only.
    await expect(page.getByRole('button', { name: 'Submit week' })).toHaveCount(0)

    // --- the source week is untouched by the copy ------------------------
    await page.goto(`/helixhr/timesheet/${SOURCE_WEEK}`)
    await expect(page.getByText('4.25 of 40 hours this week')).toBeVisible()
    await expect(page.locator('[data-status="Pending Approval"]:visible')).toHaveCount(0)

    await context.close()
  })

  test('past weeks opens the exact week it names', async ({ browser }: { browser: Browser }) => {
    test.setTimeout(60000)
    const context = await phone(browser)
    const page = await context.newPage()

    await page.goto('/helixhr/timesheet/history')
    await expect(page.getByRole('heading', { name: 'Past weeks' })).toBeVisible()

    // The row for the week the first test filed, by its own hours.
    const row = page.locator(`a[href$="/timesheet/${SOURCE_WEEK}"]`).first()
    await expect(row).toBeVisible({ timeout: 10000 })
    await row.click()

    await expect(page).toHaveURL(new RegExp(`/timesheet/${SOURCE_WEEK}$`))
    await expect(page.getByText('4.25 of 40 hours this week')).toBeVisible({ timeout: 10000 })

    // Refresh keeps the same week (P2-R12).
    await page.reload()
    await expect(page.getByText('4.25 of 40 hours this week')).toBeVisible({ timeout: 10000 })

    await context.close()
  })

  test('India and the US see the same Monday-Sunday week', async ({
    browser,
  }: {
    browser: Browser
  }) => {
    test.setTimeout(60000)
    // P2-AE3, P2-U6 scenario 6. The week is the *user's* calendar week,
    // resolved from the server's bootstrap timezone -- the browser's own
    // zone is never an input. This page computed its week with
    // `new Date('YYYY-MM-DD').getDay()` until P2-U6, which put an employee
    // west of Greenwich on the previous week.
    const labels: string[] = []
    for (const timezoneId of ['Asia/Kolkata', 'America/Los_Angeles']) {
      const context = await browser.newContext({
        storageState: 'tests/.auth/employee.json',
        viewport: PHONE,
        timezoneId,
      })
      const page = await context.newPage()
      await page.goto('/helixhr/timesheet')
      const days = page.getByRole('tab')
      await expect(days).toHaveCount(7)
      labels.push(
        (await days.allTextContents()).join('|') +
          '::' +
          (await page.getByRole('tab').first().getAttribute('aria-label')),
      )
      await context.close()
    }
    expect(labels[0]).toBe(labels[1])
  })

  test('a part-hour day total is shown exactly, not rounded to whole hours', async ({
    browser,
  }: {
    browser: Browser
  }) => {
    // The reported defect: the desktop grid's Day total row rendered through
    // `toFixed(0)`, so a 7.1 day read "7" and a 7.9 day read "8" while the
    // row and week totals beside them still added up to the real figure --
    // three cells disagreeing about one week. The source week already
    // carries 4.25 on its Monday from the first test, which is the same
    // defect a step along: `toFixed(1)` would report it as "4.3".
    const context = await browser.newContext({
      storageState: 'tests/.auth/employee.json',
      viewport: { width: 1280, height: 900 },
    })
    const page = await context.newPage()

    await page.goto(`/helixhr/timesheet/${SOURCE_WEEK}`)
    await expect(page.getByRole('heading', { name: 'Timesheet' })).toBeVisible()

    const dayTotals = page.getByRole('row').filter({ hasText: 'Day total' })
    await expect(dayTotals.getByRole('cell').first()).toHaveText('4.25')

    await context.close()
  })

  test('one line keeps a separate note per day, round-trips them, and Copy day copies the source day, not the line', async ({
    browser,
  }: {
    browser: Browser
  }) => {
    // P7-U7, R10, R11. Runs last in this file's serial sequence, after the
    // source week already carries 4.25h on its Monday from the first test
    // -- this test only adds to it, so it cannot disturb the day-total and
    // history assertions that already ran against that week.
    test.setTimeout(60000)
    const context = await phone(browser)
    const page = await context.newPage()

    await page.goto(`/helixhr/timesheet/${SOURCE_WEEK}`)
    await expect(page.getByRole('heading', { name: 'Timesheet' })).toBeVisible()
    const dayList = page.getByTestId('week-days')

    // Monday already books this project (from the first test); give that
    // day's row its own note.
    await page.getByRole('tab', { name: /^Mon / }).click()
    const note = dayList.getByLabel(/^Note, row/)
    await note.fill("Monday's own note")
    await note.blur()

    // Wednesday: the *same* project, so this is the same line -- but a
    // different note. Before P7-U7 a note lived on the line, so this could
    // never have been expressed; the regression it guards is one day's
    // note silently overwriting, or being overwritten by, the other's.
    await page.getByRole('tab', { name: /^Wed / }).click()
    await dayList.getByRole('button', { name: /Add time to Wed/ }).click()
    await dayList.getByLabel(/^Project, row/).selectOption({ label: PROJECT_NAME })
    await dayList.getByLabel(new RegExp(`^Hours on ${PROJECT_NAME}$`)).fill('2')
    const wedNote = dayList.getByLabel(/^Note, row/)
    await wedNote.fill("Wednesday's different note")
    await wedNote.blur()

    // The note sits behind the day's own entry affordance rather than as
    // seven always-visible inputs, so this phone layout never needs to
    // scroll sideways to reach it.
    const overflows = await dayList.evaluate((el) => el.scrollWidth > el.clientWidth + 1)
    expect(overflows).toBe(false)

    await expect(page.getByText('Unsaved changes')).toBeVisible()
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(page.getByText('Saved just now')).toBeVisible({ timeout: 10000 })

    // Reload from the server -- not just the in-memory model -- and check
    // each day still carries its own note rather than the other's (R11).
    await page.reload()
    await page.getByRole('tab', { name: /^Mon / }).click()
    await expect(dayList.getByLabel(/^Note, row/)).toHaveValue("Monday's own note")
    await page.getByRole('tab', { name: /^Wed / }).click()
    await expect(dayList.getByLabel(/^Note, row/)).toHaveValue("Wednesday's different note")

    // Thursday has nothing yet, so the nearest booked day before it --
    // Wednesday -- offers "Copy them". Accepting it must bring Wednesday's
    // note, not Monday's (an actual bug risk the plan calls out: before
    // this change the note lived on the line, so copying "rode along" by
    // accident rather than by day).
    await page.getByRole('tab', { name: /^Thu / }).click()
    await page.getByRole('button', { name: 'Copy them' }).click()
    await expect(dayList.getByLabel(/^Note, row/)).toHaveValue("Wednesday's different note")

    // Clearing a note saves as empty, not as whatever was there before.
    await dayList.getByLabel(/^Note, row/).fill('')
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(page.getByText('Saved just now')).toBeVisible({ timeout: 10000 })
    await page.reload()
    await page.getByRole('tab', { name: /^Thu / }).click()
    await expect(dayList.getByLabel(/^Note, row/)).toHaveValue('')

    await context.close()
  })

  test("the desktop grid's + note opens the field with the cursor already in it", async ({
    browser,
  }: {
    browser: Browser
  }) => {
    // P8-U4. Before this fix, clicking "+ note" only flipped a reactive
    // flag -- the input rendered on the next tick with nothing focused, so
    // typing took a second click to place the cursor. This types
    // immediately after the one click that opens the field.
    test.setTimeout(60000)
    const context = await browser.newContext({
      storageState: 'tests/.auth/employee.json',
      viewport: { width: 1280, height: 900 },
    })
    const page = await context.newPage()

    await page.goto(`/helixhr/timesheet/${SOURCE_WEEK}`)
    await expect(page.getByRole('heading', { name: 'Timesheet' })).toBeVisible()

    // Monday's row already books PROJECT_NAME (from the first test in this
    // file) but Friday has never been touched on this line, so its note
    // toggle is still the "+ note" button rather than an already-open
    // field. Scoped to Friday's own `<td>` via the hours input beside it
    // (`Fri` here always identifies the day, regardless of which day of
    // the month it lands on) -- Thursday's note was cleared to empty by an
    // earlier test and would also render "+ note", so `.first()` over the
    // whole row is not safe.
    const fridayCell = page
      .locator('td')
      .filter({ has: page.getByLabel(new RegExp(`^${PROJECT_NAME}, Fri`)) })
    await fridayCell.getByRole('button', { name: '+ note' }).click()

    const note = page.getByLabel(new RegExp(`^Note for ${PROJECT_NAME}, Fri`))
    await expect(note).toBeVisible()
    await expect(note).toBeFocused()
    await page.keyboard.type("Friday's note, typed without a second click")
    await expect(note).toHaveValue("Friday's note, typed without a second click")

    // Visual: the note field reads as a field at rest, not as loose text --
    // it carries the same bordered, non-transparent treatment as the hours
    // input beside it (P8-U4's other half of the screenshot).
    await expect(note).toHaveCSS('border-style', 'solid')
    const borderColor = await note.evaluate((el) => getComputedStyle(el).borderColor)
    expect(borderColor).not.toBe('rgba(0, 0, 0, 0)')

    await context.close()
  })

  test('a new row offers a real project picker and tells the employee to start there', async ({
    browser,
  }: {
    browser: Browser
  }) => {
    // Employees read the borderless "Pick a project" text as "you have no
    // projects". The picker is a bordered select with an accessible name, an
    // empty row says where to start, and the task picker waits on a project.
    // Nothing is saved: the row is dropped with the page.
    const context = await browser.newContext({
      storageState: 'tests/.auth/employee.json',
      viewport: { width: 1280, height: 900 },
    })
    const page = await context.newPage()
    await page.goto(`/helixhr/timesheet/${SOURCE_WEEK}`)
    const grid = page.getByTestId('week-grid')
    await grid.getByRole('button', { name: '+ Add a project row' }).click()

    const picker = grid.getByRole('combobox', { name: /^Project, row/ }).last()
    await expect(picker).toBeVisible()
    await expect(picker.locator('option:checked')).toHaveText('Choose a project')
    await expect(picker).toHaveCSS('border-style', 'solid')
    expect(await picker.evaluate((el) => getComputedStyle(el).borderColor)).not.toBe(
      'rgba(0, 0, 0, 0)',
    )
    await expect(grid.getByTestId('start-here').last()).toHaveText(
      'Start here: choose a project, then enter hours.',
    )
    const task = grid.getByRole('combobox', { name: /^Task, row/ }).last()
    await expect(task).toBeDisabled()

    await picker.selectOption({ label: PROJECT_NAME })
    await expect(task).toBeEnabled()
    await expect(grid.getByTestId('start-here')).toHaveCount(0)
    await context.close()
  })

  test('an employee on no project is told so, with a way to ask HR', async ({
    browser,
  }: {
    browser: Browser
  }) => {
    const context = await phone(browser)
    const page = await context.newPage()
    await page.route('**/api/method/helixhr.api.get_my_projects*', (route) =>
      route.fulfill({ json: { message: [] } }),
    )
    await page.goto(`/helixhr/timesheet/${SOURCE_WEEK}`)
    const empty = page.getByTestId('no-projects')
    await expect(empty).toBeVisible()
    await expect(empty).toContainText("You're not on any project yet")
    await expect(empty.getByRole('link', { name: 'Ask HR' })).toBeVisible()
    await expect(page.getByRole('combobox', { name: /^Project, row/ })).toHaveCount(0)
    await context.close()
  })
  // Plan 2026-10-05-001 U5 (R1, R3, R4). The month overview opens the week
  // it names, and the pending week's banner offers Recall as the primary
  // action. TARGET_WEEK is Pending Approval after the first test.
  test('the month overview opens a missing week, and a pending week offers Recall', async ({
    browser,
  }: {
    browser: Browser
  }) => {
    test.setTimeout(60000)
    const context = await browser.newContext({
      storageState: 'tests/.auth/employee.json',
      viewport: { width: 1280, height: 900 },
    })
    const page = await context.newPage()
    const month = SOURCE_WEEK.slice(0, 7)

    await page.goto(`/helixhr/timesheet?month=${month}`)
    const weeks = page.getByTestId('month-weeks')
    const missing = weeks.getByRole('link', { name: /, missing$/ }).first()
    await expect(missing).toBeVisible({ timeout: 10000 })
    const monday = await missing.getAttribute('data-week')
    await missing.click()
    await expect(page).toHaveURL(new RegExp(`/timesheet/${monday}\\?month=${month}$`))
    await expect(weeks.locator(`[data-week="${monday}"]`)).toHaveAttribute('aria-current', 'page')

    await page.goto(`/helixhr/timesheet/${TARGET_WEEK}`)
    const banner = page.getByTestId('week-banner')
    await expect(banner).toContainText('Waiting for', { timeout: 10000 })
    await expect(banner.getByRole('button', { name: 'Recall week' })).toBeVisible()
    await expect(
      page.getByTestId('month-weeks').locator(`[data-week="${TARGET_WEEK}"]`),
    ).toHaveAttribute('aria-label', /Waiting/)

    await context.close()
  })

  // Plan 2026-10-17-001 U9 (R14, EP-02). The daily visit needs no scroll:
  // on a phone, /timesheet opens on this week with today's day editor in the
  // first screen, and the month waits underneath as one summary row.
  test("on a phone, today's day editor is in the first screen and the month folds under it", async ({
    browser,
  }: {
    browser: Browser
  }) => {
    const context = await phone(browser)
    const page = await context.newPage()
    await page.goto('/helixhr/timesheet')
    const editor = page.getByTestId('week-days').getByRole('heading', { level: 2 }).first()
    await expect(editor).toBeVisible({ timeout: 10000 })
    const box = (await editor.boundingBox())!
    // Above the fixed bottom tab bar (56px), without scrolling.
    expect(box.y + box.height).toBeLessThanOrEqual(PHONE.height - 56)

    const summary = page.getByTestId('month-summary')
    await expect(summary).toHaveAttribute('aria-expanded', 'false')
    expect((await summary.boundingBox())!.y).toBeGreaterThan(box.y)
    await expect(page.getByTestId('month-weeks')).toBeHidden()
    await summary.click()
    await expect(summary).toHaveAttribute('aria-expanded', 'true')
    await expect(page.getByTestId('month-weeks').getByRole('link').first()).toBeVisible()
    await context.close()
  })

  // Phone: the overview is a vertical list of the same links.
  test('the month overview is a vertical list on a phone', async ({
    browser,
  }: {
    browser: Browser
  }) => {
    const context = await phone(browser)
    const page = await context.newPage()
    await page.goto(`/helixhr/timesheet/${SOURCE_WEEK}`)
    // U9 (EP-02): on a phone the month folds into one row under the week.
    await page.getByTestId('month-summary').click()
    const links = page.getByTestId('month-weeks').getByRole('link')
    await expect(links.first()).toBeVisible({ timeout: 10000 })
    const [a, b] = [await links.nth(0).boundingBox(), await links.nth(1).boundingBox()]
    expect(b!.y).toBeGreaterThan(a!.y + a!.height - 1)
    await page.getByRole('button', { name: 'Next month' }).click()
    await expect(page).toHaveURL(/\?month=\d{4}-\d{2}$/)
    await context.close()
  })

  // frappe-ui keeps whichever response landed last. Two quick week changes
  // whose answers cross must leave the page on the week it names, not on the
  // week that happened to answer late. The first test's weeks are used:
  // SOURCE_WEEK is a draft with hours, TARGET_WEEK is waiting on a manager.
  async function holdWeek(page: Page, week: string, ms: number) {
    await page.route('**/api/method/helixhr.api.get_my_week*', async (route) => {
      const request = route.request()
      const asked = request.postData()
        ? request.postDataJSON()?.week_start
        : new URL(request.url()).searchParams.get('week_start')
      if (asked === week) {
        await new Promise((resolve) => setTimeout(resolve, ms))
      }
      await route.continue()
    })
  }

  async function weekHours(weekStart: string) {
    const api = await admin()
    const employee = await getValue(api, 'Employee', { user_id: 'employee@helixhr.test' }, 'name')
    const sheets = await api.get(
      '/api/method/frappe.client.get_list?doctype=Timesheet&filters=' +
        encodeURIComponent(
          JSON.stringify({ employee, start_date: weekStart, docstatus: ['!=', 2] }),
        ) +
        '&fields=' +
        encodeURIComponent(JSON.stringify(['name', 'total_hours'])) +
        '&limit_page_length=0',
    )
    const rows = (await sheets.json())?.message || []
    await api.dispose()
    return rows.map((row: { total_hours: number }) => row.total_hours)
  }

  test('a week that answers late does not replace the week the page is on, and Save still writes that week', async ({
    browser,
  }: {
    browser: Browser
  }) => {
    test.setTimeout(60000)
    const [before] = await weekHours(SOURCE_WEEK)
    expect(before).toBeGreaterThan(0)
    const context = await phone(browser)
    const page = await context.newPage()
    // Opens on the week after TARGET_WEEK; two steps back reach SOURCE_WEEK.
    await page.goto(`/helixhr/timesheet/${addDays(TARGET_WEEK, 7)}`)
    await expect(page.getByTestId('week-days')).toBeVisible({ timeout: 10000 })
    await page.getByRole('button', { name: 'Previous week' }).click()
    await expect(page).toHaveURL(new RegExp(`/timesheet/${TARGET_WEEK}$`))
    await expect(page.getByTestId('week-banner')).toBeVisible()
    await page.getByRole('button', { name: 'Previous week' }).click()
    await expect(page).toHaveURL(new RegExp(`/timesheet/${SOURCE_WEEK}$`))
    await expect(page.getByTestId('week-banner')).toHaveCount(0)
    // The loading state hides the arrows, so the second change is Back then
    // Forward: the earlier week is asked for, and the page moves on before
    // it answers.
    await holdWeek(page, TARGET_WEEK, 1500)
    await page.goBack()
    await expect(page).toHaveURL(new RegExp(`/timesheet/${TARGET_WEEK}$`))
    await page.goForward()
    await expect(page).toHaveURL(new RegExp(`/timesheet/${SOURCE_WEEK}$`))
    const total = page.getByText(`${before} of 40 hours this week`)
    await expect(total).toBeVisible({ timeout: 10000 })

    // Let the held answer land, then check it changed nothing.
    await page.waitForTimeout(2500)
    await expect(page.getByTestId('week-banner')).toHaveCount(0)
    await expect(total).toBeVisible()
    const save = page.getByRole('button', { name: 'Save', exact: true })
    await expect(save).toBeEnabled()
    await save.click()
    await expect(page.getByText('Saved just now')).toBeVisible({ timeout: 10000 })

    expect(await weekHours(SOURCE_WEEK)).toEqual([before])
    await context.close()
  })

  test('the banner and the change token stay on the current week when the earlier week lands last', async ({
    browser,
  }: {
    browser: Browser
  }) => {
    test.setTimeout(60000)
    const context = await phone(browser)
    const page = await context.newPage()
    await page.goto(`/helixhr/timesheet/${addDays(SOURCE_WEEK, -7)}`)
    await expect(page.getByTestId('week-days')).toBeVisible({ timeout: 10000 })
    await page.getByRole('button', { name: 'Next week' }).click()
    await expect(page).toHaveURL(new RegExp(`/timesheet/${SOURCE_WEEK}$`))
    await page.getByRole('button', { name: 'Next week' }).click()
    await expect(page).toHaveURL(new RegExp(`/timesheet/${TARGET_WEEK}$`))
    await holdWeek(page, SOURCE_WEEK, 1500)
    await page.goBack()
    await expect(page).toHaveURL(new RegExp(`/timesheet/${SOURCE_WEEK}$`))
    await page.goForward()
    await expect(page).toHaveURL(new RegExp(`/timesheet/${TARGET_WEEK}$`))
    const banner = page.getByTestId('week-banner')
    await expect(banner).toContainText('Waiting for', { timeout: 10000 })
    await page.waitForTimeout(2000)
    await expect(banner).toContainText('Waiting for')

    // Recall carries the week's own `modified`; the request is stopped before
    // it changes anything, so the week stays pending for the next test.
    let sent: string | undefined
    await page.route('**/api/method/helixhr.api.recall_my_week*', (route) => {
      sent = route.request().postDataJSON()?.expected_modified
      return route.abort()
    })
    await banner.getByRole('button', { name: 'Recall week' }).click()
    await expect.poll(() => sent).toBeTruthy()

    const api = await admin()
    const employee = await getValue(api, 'Employee', { user_id: 'employee@helixhr.test' }, 'name')
    const modified = await getValue(
      api,
      'Timesheet',
      { employee, start_date: TARGET_WEEK, docstatus: ['!=', 2] },
      'modified',
    )
    expect(String(modified).slice(0, 19)).toBe(String(sent).slice(0, 19))
    await api.dispose()
    await context.close()
  })
})
