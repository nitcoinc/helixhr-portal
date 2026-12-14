import { test, expect, request, type APIRequestContext, type Page } from './fixtures'

// Plan 2026-10-04-001 U3/U4: the catalog-driven Reports page.
//   /helixhr/reports          catalog from `get_report_catalog`
//   /helixhr/reports/<key>    filter bar, explicit Run, shaped table
//
// "Leave ledger" is the report under test because its fixture data is
// deterministic: `setup_playwright_fixtures` books a submitted 5-day Casual
// Leave allocation for the main fixture employee (`ensure_leave_allocation`),
// which HRMS records as a Leave Ledger Entry spanning this calendar year into
// the next. A wide from/to window picks it up on any day the suite runs.
const COLLEAGUE_NAME = 'Manager'
const WIDE_FROM = '2000-01-01'
const WIDE_TO = '2100-01-01'
const LEDGER_URL = `/helixhr/reports/leave_ledger?from_date=${WIDE_FROM}&to_date=${WIDE_TO}`

async function openHrNav(page) {
  await page.goto('/helixhr/')
  // U15: the HR section starts collapsed on a first visit.
  const hrSection = page.getByRole('button', { name: 'HR', exact: true })
  if ((await hrSection.getAttribute('aria-expanded')) === 'false') await hrSection.click()
}

test.describe('hr', () => {
  test.beforeEach(async ({}, testInfo) => {
    test.skip(testInfo.project.name !== 'hr', 'the HR Manager branch; other tiers are U6')
  })

  test('the catalog lists four families and search narrows it', async ({ page }) => {
    await openHrNav(page)
    await expect(page.getByRole('link', { name: 'Reports' })).toBeVisible()

    await page.goto('/helixhr/reports')
    await expect(page.getByRole('heading', { name: 'Reports' })).toBeVisible()
    for (const family of ['Time', 'Attendance', 'Leave', 'People']) {
      await expect(page.getByRole('heading', { name: family, exact: true })).toBeVisible()
    }
    await expect(page.getByText(/Salary|Payroll/i)).toHaveCount(0)

    await page.getByLabel('Find a report').fill('late')
    await expect(page.getByRole('link', { name: /Shift attendance/ })).toBeVisible()
    await expect(page.getByRole('link', { name: /Leave ledger/ })).toHaveCount(0)

    await page.getByLabel('Find a report').fill('zzzz-nothing')
    await expect(page.getByText('No report matches')).toBeVisible()
  })

  test('opening a report waits for Run, then renders a real table', async ({ page }) => {
    await page.goto('/helixhr/reports')
    await page.getByRole('link', { name: /Leave ledger/ }).click()
    await expect(page).toHaveURL(/\/helixhr\/reports\/leave_ledger/)
    await expect(page.getByRole('heading', { name: 'Leave ledger', exact: true })).toBeVisible()
    await expect(page.getByText('Choose filters, then press Run report.')).toBeVisible()
    await expect(page.locator('table')).toHaveCount(0)

    await page.getByLabel('From').fill(WIDE_FROM)
    await page.getByLabel('To').fill(WIDE_TO)
    await page.getByRole('button', { name: 'Run report' }).click()
    await expect(page).toHaveURL(/from_date=2000-01-01/)

    const table = page.locator('table')
    await expect(table.getByRole('cell', { name: 'Casual Leave' }).first()).toBeVisible()
    await expect(table.locator('caption')).toHaveText('Leave ledger')

    const leavesHeader = table.getByRole('columnheader', { name: 'Leaves' })
    await expect(leavesHeader).toHaveClass(/text-right/)
    const leavesCell = table.locator('tbody').getByRole('cell', { name: '5', exact: true }).first()
    await expect(leavesCell).toHaveClass(/tabular/)
    await expect(leavesCell).toHaveClass(/text-right/)
    await expect(table.locator('tfoot tr[data-kind="total"]')).toBeVisible()

    await expect(table.getByText(/\$|currency|amount|rate/i)).toHaveCount(0)
  })

  test('a link with filters runs on open; later edits mark results stale', async ({ page }) => {
    await page.goto(LEDGER_URL)
    await expect(page.locator('table').getByRole('cell', { name: 'Casual Leave' }).first()).toBeVisible()

    await page.getByLabel('From', { exact: true }).fill('2001-01-01')
    await expect(page.getByText(/results are out of date/)).toBeVisible()
    await page.getByRole('button', { name: 'Run report' }).click()
    await expect(page.getByText(/results are out of date/)).toHaveCount(0)
  })

  test('sorting, grouping and hidden columns ride in the URL', async ({ page }) => {
    await page.goto(LEDGER_URL)
    const table = page.locator('table')
    await expect(table.getByRole('cell', { name: 'Casual Leave' }).first()).toBeVisible()

    await table.getByRole('button', { name: /Leaves/ }).click()
    await expect(table.getByRole('columnheader', { name: /Leaves/ })).toHaveAttribute('aria-sort', 'descending')
    await expect(page).toHaveURL(/sort=-leaves/)

    await page.getByLabel('Group by').selectOption('leave_type')
    await expect(page.getByLabel('Then by')).toBeEnabled()
    await page.getByRole('button', { name: 'Run report' }).click()
    await expect(page).toHaveURL(/group=leave_type/)
    await expect(table.locator('tbody tr[data-kind="subtotal"]').first()).toBeVisible()

    await page.getByRole('button', { name: /^Columns/ }).click()
    await page.getByRole('checkbox', { name: 'Leaves' }).uncheck()
    await expect(table.getByRole('columnheader', { name: /Leaves/ })).toHaveCount(0)
    await expect(page).toHaveURL(/hide=[^&]*leaves/)

    // Reloading the URL restores all three.
    await page.reload()
    await expect(table.locator('tbody tr[data-kind="subtotal"]').first()).toBeVisible()
    await expect(table.getByRole('columnheader', { name: /Leaves/ })).toHaveCount(0)
  })

  test('an ID beside its name is hidden by default; grouping on it is labelled by the name', async ({ page }) => {
    await page.goto(`${LEDGER_URL}&group=employee`)
    const table = page.locator('table')
    await expect(table.getByRole('cell', { name: 'Casual Leave' }).first()).toBeVisible()
    await expect(table.getByRole('columnheader', { name: /Employee name/i })).toBeVisible()
    await expect(table.getByRole('columnheader', { name: 'Employee', exact: true })).toHaveCount(0)
    await expect(table.getByText(/HR-EMP-/)).toHaveCount(0)
    const subtotal = table.locator('tbody tr[data-kind="subtotal"]').first()
    await expect(subtotal).toBeVisible()
    await expect(subtotal).not.toContainText('HR-EMP-')

    await page.getByRole('button', { name: /^Columns/ }).click()
    await page.getByRole('checkbox', { name: 'Employee', exact: true }).check()
    await expect(table.getByRole('columnheader', { name: 'Employee', exact: true })).toBeVisible()
    await expect(page).toHaveURL(/hide=(&|$)/)
  })

  test('the employee picker is a scoped combobox; empty and narrowed read differently', async ({ page }) => {
    await page.goto(LEDGER_URL)
    await expect(page.locator('table')).toBeVisible()

    const picker = page.getByRole('combobox', { name: 'Employee' })
    // Plan 2026-10-05-001 U7: focus browses; there is no minimum length.
    await picker.focus()
    const list = page.getByRole('listbox', { name: 'Employee' })
    // The status line lives beside the listbox, so a screen reader hears it
    // change and the listbox holds options only.
    const status = page.getByRole('status').filter({ hasText: /active only|No matches/ })
    await expect(status).toHaveText('Showing active only — type to search completed')
    await picker.fill('zzzz-no-such-person')
    await expect(status).toHaveText('No matches')
    await expect(list).toBeHidden()
    await picker.fill(COLLEAGUE_NAME)
    await page.getByRole('option', { name: new RegExp(COLLEAGUE_NAME) }).first().click()
    await page.getByRole('button', { name: 'Run report' }).click()
    await expect(page).toHaveURL(/employee=/)
    // The manager has no Leave Ledger Entry of their own.
    await expect(page.getByText('Nothing matched these filters')).toBeVisible()

    await page.getByRole('button', { name: 'Clear Employee' }).click()
    await expect(picker).toHaveValue('')
  })

  test('an out-of-scope employee in a link narrows to nothing and says so', async ({ page }) => {
    await page.goto(`${LEDGER_URL}&employee=NO-SUCH-EMPLOYEE-000`)
    await expect(page.getByText(/Employee: outside what you can report on/)).toBeVisible()
    await expect(page.getByText("You don't have access to this")).toHaveCount(0)
  })

  test('a required filter disables Run with a reason', async ({ page }) => {
    await page.goto('/helixhr/reports/monthly_attendance')
    await page.getByLabel('Month').fill('')
    await expect(page.getByRole('button', { name: 'Run report' })).toBeDisabled()
    await expect(page.getByText('Choose Month to run this report.')).toBeVisible()
  })

  test('a report key that is not in the catalog gets the refusal', async ({ page }) => {
    await page.goto('/helixhr/reports/not_a_report?from_date=2026-01-01')
    await expect(page.getByText("You don't have access to this")).toBeVisible()
    await expect(page.locator('table')).toHaveCount(0)
  })

  test('hours by project runs its own scoped query, with pickers and no Desk link', async ({ page }) => {
    await page.goto('/helixhr/reports/hours_by_project')
    await expect(page.getByRole('heading', { name: 'Hours by project, task and employee', exact: true })).toBeVisible()
    for (const name of ['Employee', 'Project', 'Task']) {
      await expect(page.getByRole('combobox', { name })).toBeVisible()
    }
    await expect(page.getByLabel('Period', { exact: true })).toHaveValue('last_month')
    await page.getByRole('button', { name: 'Run report' }).click()
    await expect(page.locator('[data-async-state^="report-results:"]')).not.toHaveAttribute(
      'data-async-state',
      'report-results:pending',
      { timeout: 10000 },
    )
    await expect(page.getByText("You don't have access to this")).toHaveCount(0)
    await expect(page.getByRole('button', { name: 'Open in Frappe' })).toHaveCount(0)
  })

  test('the include-pending help opens from the keyboard and describes the toggle', async ({ page }) => {
    await page.goto('/helixhr/reports/hours_by_project')
    const info = page.getByRole('button', { name: 'About Include pending approval' })
    await info.focus()
    await expect(info).toBeFocused()
    await expect(info).toHaveAttribute('aria-expanded', 'false')
    await page.keyboard.press('Enter')
    await expect(info).toHaveAttribute('aria-expanded', 'true')
    const helpId = await info.getAttribute('aria-controls')
    const help = page.locator(`[id="${helpId}"]`)
    await expect(help).toBeVisible()
    await expect(help).toContainText('waiting for approval')
    await expect(page.getByRole('checkbox', { name: 'Include pending approval' })).toHaveAttribute(
      'aria-describedby',
      helpId!,
    )
    await page.keyboard.press('Space')
    await expect(help).toBeHidden()
  })

  test('Custom period keeps the dates and moves focus to From', async ({ page }) => {
    await page.goto('/helixhr/reports/hours_by_project')
    const from = page.getByLabel('From')
    const to = page.getByLabel('To')
    const before = [await from.inputValue(), await to.inputValue()]
    await page.getByLabel('Period', { exact: true }).selectOption('custom')
    await expect(page.getByLabel('Period', { exact: true })).toHaveValue('custom')
    await expect(from).toBeFocused()
    expect([await from.inputValue(), await to.inputValue()]).toEqual(before)

    await from.fill('2099-12-31')
    await expect(page.getByText('From must be on or before To.')).toBeVisible()
  })

  test('the project picker lists options on focus, and a new project clears an incompatible task', async ({
    page,
  }) => {
    await page.goto('/helixhr/reports/hours_by_project?task=NO-SUCH-TASK-000')
    const task = page.getByRole('combobox', { name: 'Task' })
    await expect(task).toHaveValue('NO-SUCH-TASK-000')

    const project = page.getByRole('combobox', { name: 'Project' })
    await project.focus()
    const first = page.getByRole('listbox', { name: 'Project' }).getByRole('option').first()
    await expect(first).toBeVisible()
    await first.click()
    await expect(task).toHaveValue('')
  })

  test('the monthly project timesheet renders a task x day grid, detail and a PDF', async ({ page }) => {
    // `ensure_flagship_timesheet_fixture`: 2016-03, two tasks, 6.5 approved hours.
    await page.goto('/helixhr/reports/project_timesheet')
    await expect(page.getByRole('heading', { name: 'Monthly project timesheet', exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Run report' })).toBeDisabled()
    await expect(page.getByLabel('Group by')).toHaveCount(0)

    const picker = page.getByRole('combobox', { name: 'Project' })
    await picker.fill('Flagship')
    await page.getByRole('option', { name: /_Test Flagship Timesheet/ }).click()
    await page.getByLabel('Month').fill('2016-03')
    await page.getByRole('button', { name: 'Run report' }).click()

    const grid = page.getByTestId('timesheet-grid')
    await expect(grid).toBeVisible()
    const gridTable = grid.locator('table')
    await expect(gridTable.locator('thead th')).toHaveCount(1 + 31 + 1)
    await expect(gridTable.getByRole('rowheader', { name: '_Test Flagship Build' })).toBeVisible()
    await expect(gridTable.locator('tfoot tr[data-kind="grid-total"] td').last()).toHaveText('6.5')
    // Task column stays put while the days scroll sideways.
    await expect(gridTable.locator('tbody th').first()).toHaveClass(/sticky/)
    // Detail below: grouped by day, one page of rows, totals equal the grid.
    await expect(page.locator('tfoot tr[data-kind="total"]')).toContainText('6.5')
    await expect(page.getByRole('navigation', { name: 'Table pages' })).toHaveCount(0)
    await expect(page.getByText(/\$|amount|rate/i)).toHaveCount(0)

    await page.getByRole('button', { name: 'Export', exact: true }).click()
    const [download] = await Promise.all([
      page.waitForEvent('download'),
      page.getByRole('button', { name: /PDF/ }).click(),
    ])
    expect(download.suggestedFilename()).toMatch(/^helixhr_project_timesheet_2016-03_\d{8}T\d{4}\.pdf$/)
  })

  test('a grid month with more than 50 detail rows pages the detail, not the grid', async ({ page }) => {
    // The shape `run_report` returns for the monthly timesheet, with 120 detail
    // rows, so the page-size boundary is real whatever the fixture holds.
    const days = Array.from({ length: 31 }, (_, index) => ({
      day: index + 1,
      weekday: 'D',
      weekend: false,
      holiday: null,
    }))
    const detail = Array.from({ length: 120 }, (_, index) => ({
      _kind: 'row',
      date: '2016-03-01',
      task: `_Test Task ${index}`,
      hours: 1,
    }))
    await page.route('**/api/method/helixhr.api.run_report*', (route) =>
      route.fulfill({
        json: {
          message: {
            columns: [
              { fieldname: 'date', label: 'Date', fieldtype: 'Date' },
              { fieldname: 'task', label: 'Task', fieldtype: 'Data' },
              { fieldname: 'hours', label: 'Hours', fieldtype: 'Float' },
            ],
            rows: [...detail, { _kind: 'total', hours: 120 }],
            total_rows: 120,
            truncated: false,
            can_export: false,
            filters: {},
            groups_applied: [],
            totals: { hours: 120 },
            extra: {
              project_name: '_Test Flagship Timesheet',
              pending_hours: 0,
              summary: [],
              grid: {
                field: 'hours',
                days,
                rows: [{ task: '_Test Task 0', cells: days.map(() => null), total: 0 }],
                day_totals: days.map(() => null),
                grand_total: 120,
                holidays: [],
              },
            },
          },
        },
      }),
    )
    await page.goto('/helixhr/reports/project_timesheet')
    await page.getByRole('combobox', { name: 'Project' }).fill('Flagship')
    await page.getByRole('option', { name: /_Test Flagship Timesheet/ }).click()
    await page.getByLabel('Month').fill('2016-03')
    await page.getByRole('button', { name: 'Run report' }).click()

    await expect(page.getByTestId('timesheet-grid')).toBeVisible()
    await expect(page.getByRole('navigation', { name: 'Table pages' })).toBeVisible()
    await expect(page.getByText('Page 1 of 3')).toBeVisible()
    await expect(page.getByRole('table').last().locator('tbody tr')).toHaveCount(50)
    await page.getByRole('button', { name: 'Next' }).click()
    await expect(page.getByText('Page 2 of 3')).toBeVisible()
    await expect(page.getByRole('table').last().locator('tbody tr')).toHaveCount(50)
  })

  test('the Desk link stays a secondary affordance on a wrapped report', async ({ page, context }) => {
    await page.goto('/helixhr/reports/leave_ledger')
    const deskLink = page.getByRole('button', { name: 'Open in Frappe' })
    await expect(deskLink).toBeVisible()

    const [popup] = await Promise.all([context.waitForEvent('page'), deskLink.click()])
    await popup.waitForLoadState('domcontentloaded')
    expect(popup.url()).toContain('/desk/query-report/Leave%20Ledger')
    await popup.close()
  })

  // Plan 2026-10-17-001 U11 (HR-16, KTD13): the catalog remembers what this
  // viewer ran, on this device, and says nothing when it cannot.
  test('U11: Recently run appears after a run and steps aside while searching', async ({ page }) => {
    await page.goto('/helixhr/reports')
    await expect(page.getByRole('heading', { name: 'Leave', exact: true })).toBeVisible()
    await expect(page.getByTestId('report-recent')).toHaveCount(0)

    await page.goto(LEDGER_URL)
    await expect(page.locator('table').getByRole('cell', { name: 'Casual Leave' }).first()).toBeVisible()
    await page.getByRole('link', { name: /All reports/ }).click()

    const strip = page.getByTestId('report-recent')
    await expect(strip.getByRole('heading', { name: 'Recently run' })).toBeVisible()
    await expect(strip.getByRole('link', { name: 'Leave ledger' })).toBeVisible()
    // Survives a reload: it lives in this user's storage, not the page.
    await page.reload()
    await expect(strip.getByRole('link', { name: 'Leave ledger' })).toBeVisible()
    await page.getByLabel('Find a report').fill('ledger')
    await expect(strip).toHaveCount(0)
  })

  test('U11: Recently run hides when localStorage is unavailable', async ({ page }) => {
    await page.addInitScript(() => {
      const deny = () => {
        throw new DOMException('Storage is blocked', 'SecurityError')
      }
      Storage.prototype.getItem = deny
      Storage.prototype.setItem = deny
    })
    await page.goto(LEDGER_URL)
    await expect(page.locator('table').getByRole('cell', { name: 'Casual Leave' }).first()).toBeVisible()
    await page.getByRole('link', { name: /All reports/ }).click()
    await expect(page.getByRole('heading', { name: 'Leave', exact: true })).toBeVisible()
    await expect(page.getByTestId('report-recent')).toHaveCount(0)
  })

  test('the Columns panel closes on an outside click and on Escape, and Escape returns focus', async ({ page }) => {
    await page.goto(LEDGER_URL)
    await expect(page.locator('table').getByRole('cell', { name: 'Casual Leave' }).first()).toBeVisible()
    const trigger = page.getByRole('button', { name: /^Columns/ })
    const panel = page.getByRole('group', { name: 'Visible columns' })

    await trigger.click()
    await expect(panel).toBeVisible()
    await page.getByRole('heading', { name: 'Leave ledger', exact: true }).click()
    await expect(panel).toBeHidden()

    await trigger.click()
    await panel.getByRole('checkbox').first().focus()
    await page.keyboard.press('Escape')
    await expect(panel).toBeHidden()
    await expect(trigger).toBeFocused()

    // Tab out of the open panel leaves nothing behind.
    await trigger.click()
    await expect(panel).toBeVisible()
    await page.getByLabel('From', { exact: true }).focus()
    await expect(panel).toBeHidden()
  })

  test('Saved views closes on Escape and returns focus to its button', async ({ page }) => {
    await page.goto(LEDGER_URL)
    const trigger = page.getByRole('button', { name: /^Saved views/ })
    await trigger.click()
    const field = page.getByLabel('Save the current filters as')
    await expect(field).toBeVisible()
    await field.focus()
    await page.keyboard.press('Escape')
    await expect(field).toBeHidden()
    await expect(trigger).toBeFocused()
  })

  test('sorting leaves one aria-sort, marks the others sortable, and says what it did', async ({ page }) => {
    await page.goto(LEDGER_URL)
    const table = page.locator('table')
    await expect(table.getByRole('cell', { name: 'Casual Leave' }).first()).toBeVisible()
    await expect(table.locator('th[aria-sort]')).toHaveCount(0)
    await expect(table.locator('th button[aria-description="Sortable"]').first()).toBeVisible()

    await table.getByRole('button', { name: /Leaves/ }).click()
    await expect(table.locator('th[aria-sort]')).toHaveCount(1)
    await expect(table.getByRole('columnheader', { name: /Leaves/ })).toHaveAttribute('aria-sort', 'descending')
    await expect(page.getByRole('status').filter({ hasText: /^Sorted by Leaves, descending$/ })).toHaveCount(1)
  })

  test('the entity picker keeps the highlighted option in view and keeps its status outside the list', async ({
    page,
  }) => {
    const options = Array.from({ length: 15 }, (_, index) => ({
      value: `HR-EMP-9${String(index).padStart(4, '0')}`,
      label: `Person ${index + 1}`,
      description: 'Engineering',
    }))
    await page.route('**/api/method/helixhr.api.search_report_options*', (route) =>
      route.fulfill({ json: { message: options } }),
    )
    await page.goto(LEDGER_URL)
    await expect(page.locator('table')).toBeVisible()

    const picker = page.getByRole('combobox', { name: 'Employee' })
    await picker.focus()
    const list = page.getByRole('listbox', { name: 'Employee' })
    await expect(list.getByRole('option')).toHaveCount(15)
    // Everything inside the listbox is an option; the status line is not.
    await expect(list.locator(':scope > :not([role="option"])')).toHaveCount(0)
    await expect(page.getByRole('status').filter({ hasText: 'Showing active only' })).toBeVisible()

    for (let press = 0; press < 10; press += 1) await page.keyboard.press('ArrowDown')
    const active = list.getByRole('option').nth(9)
    await expect(picker).toHaveAttribute('aria-activedescendant', (await active.getAttribute('id')) as string)
    const box = await list.boundingBox()
    const target = await active.boundingBox()
    expect(target!.y).toBeGreaterThanOrEqual(box!.y - 1)
    expect(target!.y + target!.height).toBeLessThanOrEqual(box!.y + box!.height + 1)
  })

  test('the report body is a named, keyboard-scrollable region', async ({ page }) => {
    // A short window makes the 70svh scroller shorter than its rows.
    await page.setViewportSize({ width: 1280, height: 320 })
    await page.goto(LEDGER_URL)
    await expect(page.locator('table').getByRole('cell', { name: 'Casual Leave' }).first()).toBeVisible()
    const region = page.getByRole('region', { name: /Leave ledger/ })
    await expect(region).toHaveAttribute('tabindex', '0')
    const scrollable = await region.evaluate((el) => el.scrollHeight > el.clientHeight)
    test.skip(!scrollable, 'the fixture ledger is too short to scroll in this window')

    await region.focus()
    await expect(region).toBeFocused()
    await page.keyboard.press('PageDown')
    await expect.poll(() => region.evaluate((el) => el.scrollTop)).toBeGreaterThan(0)
  })

  test('the table scrolls inside itself at phone width; filters fold away', async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 700 })
    await page.goto(LEDGER_URL)
    await expect(page.locator('table').getByRole('cell', { name: 'Casual Leave' }).first()).toBeVisible()

    const toggle = page.getByRole('button', { name: /^Filters/ })
    await expect(toggle).toHaveAttribute('aria-expanded', 'false')
    await expect(page.getByRole('button', { name: 'Run report' })).toBeHidden()
    await toggle.click()
    await expect(page.getByRole('button', { name: 'Run report' })).toBeVisible()

    const pageScrollWidth = await page.evaluate(() => document.documentElement.scrollWidth)
    const viewportWidth = await page.evaluate(() => document.documentElement.clientWidth)
    expect(pageScrollWidth).toBeLessThanOrEqual(viewportWidth + 1)

    const scroller = page.locator('table').locator('..')
    expect(await scroller.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(true)
  })
})

test('an employee identity has no Reports nav item, and a direct hit names the reason', async ({
  page,
}, testInfo) => {
  test.skip(!testInfo.project.name.startsWith('employee'), 'covered by the hr branch above')

  await page.goto('/helixhr/')
  await expect(page.getByRole('link', { name: 'Reports' })).toHaveCount(0)

  await page.goto('/helixhr/reports')
  await expect(page.getByText("You don't have access to this")).toBeVisible()
  await expect(page.getByRole('link', { name: /Leave balance/ })).toHaveCount(0)

  await page.goto('/helixhr/reports/leave_ledger?from_date=2026-01-01')
  await expect(page.getByText("You don't have access to this")).toBeVisible()
})

test('an IT Team identity is refused the same way, with no Desk-bound link visible', async ({
  page,
}, testInfo) => {
  test.skip(testInfo.project.name !== 'it', 'this is the one negative assertion this project exists for')

  await page.goto('/helixhr/')
  await expect(page.getByRole('link', { name: 'Reports' })).toHaveCount(0)

  await page.goto('/helixhr/reports')
  await expect(page.getByText("You don't have access to this")).toBeVisible()
  await expect(page.getByRole('button', { name: 'Open in Frappe' })).toHaveCount(0)
})

// Plan 2026-10-04-001 U5/U6: export, the export log, the access matrix, and
// the report tiers. HR User, Delivery Manager and Report Manager are seeded by
// `setup_playwright_fixtures` and signed in here on a clean context, the same
// way email-templates.spec.ts signs in its Portal Admin.
const SITE_HOST = process.env.SITE_HOST || 'test_site'
const PASSWORD = process.env.TEST_USER_PASSWORD || 'Helixhr-Test-Fixture-2026!'
const HR_USER = 'hr-user@helixhr.test'
const DELIVERY_MANAGER = 'delivery-manager@helixhr.test'
const REPORT_MANAGER = 'report-manager@helixhr.test'
const HR_MANAGER = 'hr-manager-employee@helixhr.test'
const PORTAL_ADMIN = 'portal-admin@helixhr.test'
// Plan 2026-10-19-001 R7: the matrix is global, so changing it needs a
// Portal Admin on All orgs (`ensure_people_access_fixtures`); the named-org
// Portal Admin above only reads it.
const PORTAL_ADMIN_ALL = 'portal-admin-all@helixhr.test'

async function apiAs(baseURL: string | undefined, user: string): Promise<APIRequestContext> {
  const api = await request.newContext({ baseURL, extraHTTPHeaders: { Host: SITE_HOST } })
  const login = await api.post('/api/method/login', { form: { usr: user, pwd: PASSWORD } })
  expect(login.ok(), `login as ${user}`).toBeTruthy()
  return api
}

async function signInAs(page: Page, baseURL: string | undefined, user: string) {
  const api = await apiAs(baseURL, user)
  const state = await api.storageState()
  await api.dispose()
  await page.context().clearCookies()
  await page.context().addCookies(state.cookies)
}

test.describe('export', () => {
  test.beforeEach(async ({}, testInfo) => {
    test.skip(testInfo.project.name !== 'hr', 'HR Manager exports; tiers are below')
  })

  test('Export is a disclosure: Escape and a chosen format return focus to its button', async ({ page }) => {
    await page.goto(LEDGER_URL)
    await expect(page.locator('table').getByRole('cell', { name: 'Casual Leave' }).first()).toBeVisible()
    const trigger = page.getByRole('button', { name: 'Export', exact: true })
    const csv = page.getByRole('button', { name: /CSV/ })

    await expect(page.getByRole('menu')).toHaveCount(0)
    await trigger.focus()
    await page.keyboard.press('Enter')
    await expect(trigger).toHaveAttribute('aria-expanded', 'true')
    await expect(page.getByRole('menu')).toHaveCount(0)
    await expect(page.getByRole('menuitem')).toHaveCount(0)
    await page.keyboard.press('Tab')
    await page.keyboard.press('Tab')
    await expect(csv).toBeFocused()
    await page.keyboard.press('Escape')
    await expect(csv).toBeHidden()
    await expect(trigger).toBeFocused()
    await expect(trigger).toHaveAttribute('aria-expanded', 'false')

    // Tabbing past the last format closes it too.
    await page.keyboard.press('Enter')
    await expect(csv).toBeVisible()
    for (let press = 0; press < 4; press += 1) await page.keyboard.press('Tab')
    await expect(csv).toBeHidden()

    // Choosing a format hands focus back as well.
    await trigger.click()
    const [download] = await Promise.all([page.waitForEvent('download'), csv.click()])
    expect(download.suggestedFilename()).toMatch(/\.csv$/)
    await expect(trigger).toBeFocused()
  })

  test('My exports closes on Escape and returns focus to its toggle', async ({ page }) => {
    await page.route('**/api/method/helixhr.api.list_my_exports*', (route) =>
      route.fulfill({ json: { message: [] } }),
    )
    await page.goto(LEDGER_URL)
    const toggle = page.getByTestId('my-exports-toggle')
    await toggle.click()
    const panel = page.getByTestId('my-exports')
    await expect(panel).toBeVisible()
    await toggle.focus()
    await page.keyboard.press('Escape')
    await expect(panel).toBeHidden()
    await expect(toggle).toBeFocused()
    await toggle.click()
    await page.getByRole('heading', { name: 'Leave ledger', exact: true }).click()
    await expect(panel).toBeHidden()
  })

  test('CSV export downloads a named file and lands in the export log', async ({ page, baseURL }) => {
    await page.goto(LEDGER_URL)
    await expect(page.locator('table').getByRole('cell', { name: 'Casual Leave' }).first()).toBeVisible()

    await page.getByRole('button', { name: 'Export', exact: true }).click()
    const [download] = await Promise.all([
      page.waitForEvent('download'),
      page.getByRole('button', { name: /CSV/ }).click(),
    ])
    expect(download.suggestedFilename()).toMatch(/^helixhr_leave_ledger_2000-01-01_2100-01-01_\d{8}T\d{4}\.csv$/)

    // The export log is Portal Admin / System Manager only now (plan
    // 2026-10-06-001 U3, R6); HR Manager still runs the export, so sign in
    // as the Portal Admin to read the row back.
    await signInAs(page, baseURL, PORTAL_ADMIN)
    await page.goto('/helixhr/reports')
    // The Portal Admin has no report role, so the log is the page's only
    // view: shown straight away, with no one-item tab bar (AI-09).
    await expect(page.getByRole('heading', { name: 'Export log' })).toBeVisible()
    await expect(page.getByRole('tablist', { name: 'Reports sections' })).toHaveCount(0)
    await expect(page.getByTestId('export-log-row').first()).toContainText('Leave ledger')
    await expect(page.getByTestId('export-log-row').first()).toContainText('CSV')
  })
})

test.describe('report tiers', () => {
  test.describe.configure({ mode: 'serial' })
  test.use({ storageState: { cookies: [], origins: [] } })
  test.beforeEach(async ({}, testInfo) => {
    test.skip(testInfo.project.name !== 'hr', 'runs once, in the hr project')
  })

  test('a Delivery Manager sees only project-scoped reports', async ({ page, baseURL }) => {
    await signInAs(page, baseURL, DELIVERY_MANAGER)
    await page.goto('/helixhr/reports')
    await expect(page.getByRole('link', { name: /Hours by project/ })).toBeVisible()
    await expect(page.getByRole('link', { name: /Leave ledger/ })).toHaveCount(0)
    await expect(page.getByRole('tab', { name: 'Export log' })).toHaveCount(0)
    await expect(page.getByRole('heading', { name: 'Export log' })).toHaveCount(0)
  })

  test('a Report Manager sees every family and may export', async ({ page, baseURL }) => {
    await signInAs(page, baseURL, REPORT_MANAGER)
    await page.goto('/helixhr/reports')
    for (const family of ['Time', 'Attendance', 'Leave', 'People']) {
      await expect(page.getByRole('heading', { name: family, exact: true })).toBeVisible()
    }
    await page.goto('/helixhr/reports/leave_ledger')
    await expect(page.getByRole('button', { name: 'Export', exact: true })).toBeEnabled()
    await expect(page.getByRole('button', { name: 'Open in Frappe' })).toHaveCount(0)
  })

  test('an All-orgs Portal Admin grants HR User export in Settings; HR User sees it after reload', async ({
    page,
    baseURL,
  }) => {
    const admin = await apiAs(baseURL, PORTAL_ADMIN_ALL)
    const restore = async (flags: object) => {
      const response = await admin.post('/api/method/helixhr.api.save_report_access', {
        data: { rows: [{ key: 'leave_ledger', ...flags }] },
      })
      expect(response.ok()).toBeTruthy()
    }
    await restore({ hr_user_run: 1, hr_user_export: 0 })
    try {
      await signInAs(page, baseURL, HR_USER)
      await page.setViewportSize({ width: 390, height: 844 })
      await page.goto('/helixhr/reports/leave_ledger')
      const exportButton = page.getByRole('button', { name: 'Export', exact: true })
      await expect(exportButton).toBeDisabled()
      await expect(exportButton).toHaveAccessibleDescription(/not export it/)
      // A disabled button takes no hover and no focus, so the reason is text.
      await expect(page.getByText(/run this report, not export it/)).toBeVisible()
      await page.setViewportSize({ width: 1280, height: 720 })

      await signInAs(page, baseURL, PORTAL_ADMIN_ALL)
      await page.goto('/helixhr/settings/report-access')
      const cell = page.getByRole('checkbox', { name: 'Leave ledger: HR User export' })
      await cell.check()
      // Delivery Manager cells on a company-only report are a dash, not a
      // dead checkbox, described by the column footnote (U11, AI-05).
      await expect(page.getByRole('checkbox', { name: 'Leave ledger: Delivery Manager run' })).toHaveCount(0)
      await expect(page.getByTestId('access-na-leave_ledger-dm_run')).toHaveAccessibleDescription(/no project scope/)
      await expect(page.getByTestId('access-save-bar')).toContainText('1 unsaved change')
      await page.getByRole('button', { name: 'Save', exact: true }).click()
      await expect(page.getByText('Saved 1 report.')).toBeVisible()

      await signInAs(page, baseURL, HR_USER)
      await page.goto('/helixhr/reports/leave_ledger')
      await expect(page.getByRole('button', { name: 'Export', exact: true })).toBeEnabled()
    } finally {
      await restore({ hr_user_run: 1, hr_user_export: 0 })
      await admin.dispose()
    }
  })

  // U12: a shared view saved by HR Manager opens for an HR User in the same
  // company and runs as them.
  test('HR Manager shares a saved view; HR User applies it', async ({ page, baseURL }) => {
    const label = `E2E shared ${Date.now()}`
    const admin = await apiAs(baseURL, HR_MANAGER)
    // The grant is a Portal Admin action since plan 2026-10-06-001 U3;
    // `admin` stays HR Manager for the saved-view cleanup below, which is
    // not portal-admin work.
    const portalAdmin = await apiAs(baseURL, PORTAL_ADMIN_ALL)
    const grant = await portalAdmin.post('/api/method/helixhr.api.save_report_access', {
      data: { rows: [{ key: 'leave_ledger', hr_user_run: 1, hr_user_export: 0 }] },
    })
    expect(grant.ok()).toBeTruthy()
    try {
      await signInAs(page, baseURL, HR_MANAGER)
      await page.goto(LEDGER_URL)
      await expect(page.locator('table').getByRole('cell', { name: 'Casual Leave' }).first()).toBeVisible()
      await page.getByRole('button', { name: /Saved views/ }).click()
      await page.getByLabel('Save the current filters as').fill(label)
      await page.getByLabel('Share with my company').check()
      await page.getByRole('button', { name: 'Save view' }).click()
      await expect(page.getByRole('button', { name: new RegExp(`^${label}`) })).toBeVisible()

      await signInAs(page, baseURL, HR_USER)
      await page.goto('/helixhr/reports/leave_ledger')
      await expect(page.getByText('Choose filters, then press Run report.')).toBeVisible()
      await page.getByRole('button', { name: /Saved views/ }).click()
      await page.getByRole('button', { name: new RegExp(`^${label}`) }).click()
      await expect(page).toHaveURL(/from_date=2000-01-01/)
      await expect(page.locator('table')).toBeVisible()
      await expect(page.getByRole('button', { name: `Delete view ${label}` })).toHaveCount(0)
    } finally {
      const listed = await admin.post('/api/method/helixhr.api.list_report_views', {
        data: { report_key: 'leave_ledger' },
      })
      for (const view of (await listed.json()).message || []) {
        if (view.label === label) {
          await admin.post('/api/method/helixhr.api.delete_report_view', { data: { name: view.name } })
        }
      }
      await portalAdmin.dispose()
      await admin.dispose()
    }
  })

  // Plan 2026-10-17-001 U11 (AI-08, AI-10, AI-11): on a phone the export log
  // is two-line rows with readable filters, and it can be narrowed.
  test('U11: the export log at 390px is two-line rows, readable filters, no sideways scroll', async ({
    page,
    baseURL,
  }) => {
    const hr = await apiAs(baseURL, HR_MANAGER)
    const exported = await hr.post('/api/method/helixhr.api.request_export', {
      data: {
        report_key: 'leave_ledger',
        format: 'csv',
        filters: JSON.stringify({ from_date: WIDE_FROM, to_date: WIDE_TO }),
      },
    })
    expect(exported.ok(), 'HR Manager exports the ledger').toBeTruthy()
    await hr.dispose()

    await signInAs(page, baseURL, PORTAL_ADMIN)
    await page.setViewportSize({ width: 390, height: 844 })
    await page.goto('/helixhr/reports')
    const item = page.getByTestId('export-log-item').first()
    await expect(item).toBeVisible()
    await expect(page.getByTestId('export-log-row').first()).toBeHidden()

    const lines = item.locator('p')
    await expect(lines).toHaveCount(2)
    await expect(lines.nth(0)).toHaveText(/^Leave ledger · CSV · \d+ rows?$/)
    await expect(lines.nth(1)).toContainText(' · ')
    const filters = item.getByTestId('export-log-filters')
    await expect(filters).toContainText('All dates')
    await expect(filters).not.toContainText('2000-01-01')
    await expect(filters).not.toContainText('from date')
    await expect(filters).toHaveAttribute('aria-expanded', 'false')
    await filters.click()
    await expect(filters).toHaveAttribute('aria-expanded', 'true')

    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
    expect(overflow).toBeLessThanOrEqual(0)

    // Report and Person narrow the loaded rows.
    await page.getByTestId('export-log-report').selectOption('leave_ledger')
    for (const row of await page.getByTestId('export-log-item').all()) {
      await expect(row).toContainText('Leave ledger')
    }
    await page.getByLabel('Person', { exact: true }).fill('zzzz-nobody')
    await expect(page.getByText('No loaded export matches these filters.')).toBeVisible()
    await page.getByRole('button', { name: 'Clear filters' }).click()
    await expect(page.getByTestId('export-log-item').first()).toBeVisible()
  })

  // HelixHR Portal Admin: Settings with only its admin sections,
  // Reports with only the export log, and no HR data.
  test('a Portal Admin reads report access, opens People & access and reads the export log, nothing more', async ({
    page,
    baseURL,
  }) => {
    await signInAs(page, baseURL, PORTAL_ADMIN)
    await page.goto('/helixhr/settings')
    await expect(page.getByTestId('settings-tab-report-access')).toBeVisible()
    await expect(page.getByTestId('settings-tab-people-access')).toBeVisible()
    await expect(page.getByTestId('settings-tab-categories')).toHaveCount(0)
    await expect(page.getByRole('heading', { name: 'Report access' })).toBeVisible()
    // Plan 2026-10-19-001 R7: a named-org Portal Admin reads the matrix and
    // cannot change it.
    await expect(page.getByTestId('report-access-read-only')).toBeVisible()
    await expect(page.getByRole('checkbox', { name: 'Leave ledger: HR User run', exact: true }).first()).toBeDisabled()

    // Plan 2026-10-19-001 U7: access is managed in People & access
    // (people-access.spec.ts covers the editor).
    await page.getByTestId('settings-tab-people-access').click()
    await expect(page).toHaveURL(/\/settings\/people-access/)
    await expect(page.getByRole('heading', { name: 'Elevated access' })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'All employees' })).toBeVisible()

    await page.goto('/helixhr/reports')
    await expect(page.getByRole('heading', { name: 'Export log' })).toBeVisible()
    await expect(page.getByRole('tablist', { name: 'Reports sections' })).toHaveCount(0)
    await expect(page.getByRole('heading', { name: 'Leave', exact: true })).toHaveCount(0)
    await expect(page.getByText("You don't have access to this")).toHaveCount(0)

    await page.goto('/helixhr/people')
    await expect(page.getByRole('link', { name: 'People' })).toHaveCount(0)
  })
})
