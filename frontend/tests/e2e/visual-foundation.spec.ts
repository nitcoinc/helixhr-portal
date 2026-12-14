import { test, expect, Browser, Page } from './fixtures'

// P2-U3. The visual and asynchronous foundation, checked rather than asserted
// in a document: one surface language, five distinguishable async states, and
// overlays that behave at the widths and input modes the plan names
// (P2-R1..P2-R9, P2-R24).
//
// Everything here is deterministic. There is no screenshot comparison and no
// third-party accessibility package -- the plan defers both -- so each check
// reads a computed value out of the real rendered page.

// Every employee route the portal has, phase by phase. The sweep is the
// whole list on purpose: a foundation check that covers the routes that
// existed when it was written stops being a foundation check the next time a
// page is added, which is how /payslips shipped fifty inert tab stops on
// /directory past a 44px floor that was already in this file (P3-U9).
const ROUTES = [
  '/helixhr/',
  '/helixhr/leave',
  '/helixhr/timesheet',
  '/helixhr/timesheet/history',
  '/helixhr/requests',
  '/helixhr/attendance',
  '/helixhr/documents',
  '/helixhr/notifications',
  '/helixhr/profile',
  // Phase 3.
  '/helixhr/payslips',
  '/helixhr/holidays',
  '/helixhr/directory',
]

/** The manager-only routes. `/team` is refused outright for an employee, so
 * it is swept in the manager project rather than excluded. */
const MANAGER_ROUTES = ['/helixhr/team']

/** The 44px floor, read off a real coarse-pointer context. Returns one line
 * per undersized control so a failure names them. */
async function undersizedControls(page: Page, routes: string[]) {
  const findings: string[] = []
  for (const route of routes) {
    await page.goto(route)
    await page.waitForLoadState('networkidle')
    findings.push(...(await undersizedOnPage(page)))
  }
  return findings
}

/** The same sweep on the page as it stands, without navigating; `scope`
 * narrows it to one region. */
async function undersizedOnPage(page: Page, scope = 'body') {
  return page.evaluate((selector) => {
    const small: string[] = []
    const root = document.querySelector(selector)
    const nodes = root ? root.querySelectorAll('button, a[href], [role="button"], select, input') : []
    for (const node of nodes) {
      const element = node as HTMLElement
      if (element.hasAttribute('disabled')) continue
      const style = getComputedStyle(element)
      if (style.display === 'none' || style.visibility === 'hidden') continue
      // A visually hidden control (the skip link before it takes focus) is
      // not a tap target; its focused size is asserted on its own.
      if (style.clip === 'rect(0px, 0px, 0px, 0px)') continue
      // Inline links inside a sentence are text, not targets; `min-height`
      // does not apply to them and WCAG 2.5.8 exempts them.
      if (style.display === 'inline') continue
      const box = element.getBoundingClientRect()
      if (box.height === 0 && box.width === 0) continue
      if (box.height < 44) {
        small.push(
          `${location.pathname} ${element.tagName}.${element.className
            .toString()
            .split(/\s+/)
            .slice(0, 3)
            .join('.')} = ${box.height.toFixed(1)}px`,
        )
      }
    }
    return small
  }, scope)
}

/** The reduced-motion contract, read off one held region. Both skeleton
 * shapes are checked -- 'card' on /requests and 'field' on the anchored
 * blocks phase 3 added -- because the resting tint is pinned per shape in
 * index.css and a rule that only covers one of them proves nothing about the
 * other. */
async function heldSkeletonStyle(page: Page, region: string) {
  const skeleton = page.locator(`[data-async-state="${region}:pending"] .animate-pulse`).first()
  await expect(skeleton).toBeVisible()
  return skeleton.evaluate((node) => {
    const computed = getComputedStyle(node)
    return { duration: computed.animationDuration, opacity: computed.opacity }
  })
}

/** Horizontal overflow of the document, in CSS pixels. Zero is the only
 * acceptable value at every supported width (P2-R3). */
async function horizontalOverflow(page: Page) {
  return page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  )
}

/** Text that a box cuts off or spills out of, read off the rendered page. A
 * fixed-height badge or a calendar cell holding text that no longer fits is
 * what a bigger text size breaks first. `overflowY` is checked whatever the
 * `overflow` value, because a spill is as unreadable as a clip. */
async function clippedText(page: Page) {
  return page.evaluate(() => {
    const found: string[] = []
    for (const element of document.body.querySelectorAll<HTMLElement>('*')) {
      const own = [...element.childNodes].some(
        (node) => node.nodeType === Node.TEXT_NODE && (node.textContent || '').trim() !== '',
      )
      if (!own) continue
      const style = getComputedStyle(element)
      if (style.display === 'none' || style.display === 'inline' || style.visibility === 'hidden') continue
      if (style.clip === 'rect(0px, 0px, 0px, 0px)') continue
      if (element.clientHeight === 0 && element.clientWidth === 0) continue
      // A name cut short with an ellipsis is a design choice; one squeezed to
      // nothing (narrower than three characters) is a clip.
      const ellipsis =
        style.textOverflow === 'ellipsis' && element.clientWidth >= 3 * parseFloat(style.fontSize)
      const clipsX =
        !ellipsis && style.overflowX !== 'visible' && element.scrollWidth > element.clientWidth + 1
      // 4px of slack: an inline badge's padding reaches past its line box.
      const clipsY = element.scrollHeight > element.clientHeight + 4
      if (clipsX || clipsY) {
        found.push(
          `${location.pathname} ${element.tagName}.${element.className
            .toString()
            .split(/\s+/)
            .slice(0, 4)
            .join('.')} "${(element.textContent || '').trim().slice(0, 30)}" ` +
            `${element.scrollWidth}x${element.scrollHeight} in ${element.clientWidth}x${element.clientHeight}`,
        )
      }
    }
    return found
  })
}

/** Every route at the given widths with the root at 32px (200% text): no
 * sideways scroll, and no text cut off by its box. */
async function expectNoClipsAtDoubleText(page: Page, routes: string[], widths = [360, 1280]) {
  await page.addInitScript(() => {
    document.addEventListener('DOMContentLoaded', () => {
      document.documentElement.style.fontSize = '32px'
    })
  })
  for (const width of widths) {
    await page.setViewportSize({ width, height: 720 })
    for (const route of routes) {
      await page.goto(route)
      await page.waitForLoadState('networkidle')
      expect(await horizontalOverflow(page), `${route} at ${width}px, 200% text`).toBe(0)
      const clipped = await clippedText(page)
      expect(clipped, `${route} at ${width}px\n${clipped.join('\n')}`).toEqual([])
    }
  }
}

/** The home page's card surface, read off the rendered page (R1, R2, R6).
 *
 * Two properties and no screenshot, because a screenshot comparison cannot
 * say what a card's corner *is* -- only that it moved. Every card the page
 * draws carries the one corner the design system declares, and every card's
 * inset is one of the two the app uses (a content card at 16px, a record row
 * at 12px).
 *
 * A divided card owns no inset itself -- its segments do -- so a
 * zero-padding card is legal only inside the quick-actions section, whose
 * segments are checked in its place.
 *
 * The last loop is the anti-regression teeth: a card redrawn by hand with
 * `rounded-xl` is caught by its computed corner, not by its class list, so
 * the check survives the next rewrite of the markup.
 */
async function cardSurfaceFindings(page: Page) {
  return page.evaluate(() => {
    const findings: string[] = []
    const main = document.querySelector('main')
    if (!main) return ['no <main> on the home page']

    const label = (el: Element) =>
      `${el.tagName.toLowerCase()}.${(el.className || '').toString().split(/\s+/).slice(0, 2).join('.')}`

    /** The four inset sides, so "is this one of the two card insets" and "is
     * this inset even" read the same way wherever an inset is measured. */
    const insets = (style: CSSStyleDeclaration) => [
      style.paddingTop,
      style.paddingRight,
      style.paddingBottom,
      style.paddingLeft,
    ]

    const cards = Array.from(main.querySelectorAll('.surface-card'))
    if (cards.length === 0) findings.push('the home page draws no .surface-card at all')

    for (const card of cards) {
      const style = getComputedStyle(card)
      if (style.borderRadius !== '8px') {
        findings.push(`${label(card)} corner is ${style.borderRadius}, not the shared 8px`)
      }
      const sides = insets(style)
      if (new Set(sides).size !== 1) {
        findings.push(`${label(card)} inset is uneven: ${sides.join('/')}`)
        continue
      }
      const inset = sides[0]
      if (inset === '0px') {
        if (!card.closest('[aria-labelledby="quick-actions-heading"]')) {
          findings.push(`${label(card)} carries no inset and is not the divided quick-actions card`)
        }
        continue
      }
      if (inset !== '12px' && inset !== '16px') {
        findings.push(`${label(card)} inset is ${inset}, not one of the two card insets`)
      }
    }

    // The divided card's segments own the inset it does not carry. Both the
    // card and its segments are required: an optional lookup here would let
    // the check pass over a quick-actions bar that rendered nothing.
    const bar = main.querySelector('[aria-labelledby="quick-actions-heading"] .surface-card')
    if (!bar) {
      findings.push('the quick-actions divided card is not on the page to check its inset')
    } else {
      const segments = Array.from(bar.querySelectorAll('a'))
      if (segments.length === 0) {
        findings.push('the quick-actions card rendered no segments to check the inset on')
      }
      for (const segment of segments) {
        const sides = insets(getComputedStyle(segment))
        if (new Set(sides).size !== 1 || sides[0] !== '12px') {
          findings.push(`${label(segment)} segment inset is ${sides.join('/')}, not 12px`)
        }
      }
    }

    // Every corner bar the on-surface one, so a card redrawn by hand at any
    // of them is caught. The preset's non-card radii are the drift the design
    // system itself records (`rounded-md` 10px, `rounded-lg` 12px,
    // `rounded-xl` 16px); `rounded-full` is 9999px and stays out of this, so
    // a pill or an avatar is not mistaken for a card.
    const OFF_SURFACE_CORNERS = ['10px', '12px', '16px']
    for (const el of Array.from(main.querySelectorAll('*'))) {
      const style = getComputedStyle(el)
      if (OFF_SURFACE_CORNERS.includes(style.borderRadius) && parseFloat(style.borderTopWidth) > 0) {
        findings.push(
          `${label(el)} is a card drawn by hand: a ${style.borderRadius} corner behind a ${style.borderTopWidth} border`,
        )
      }
    }

    return findings
  })
}

test.describe('employee', () => {
  test.beforeEach(async ({}, testInfo) => {
    test.skip(!testInfo.project.name.startsWith('employee'), 'employee-only scenarios')
  })

  // ── Scenario 1 ────────────────────────────────────────────────────────
  test('a failed request is an unavailable panel with Retry, never an empty list (P2-AE8)', async ({
    page,
  }) => {
    // Only the list call fails. The bootstrap still succeeds, so this is a
    // section failure inside a healthy portal -- exactly the case that used
    // to render as "You have no requests yet". P2-U8 moved Requests off
    // `frappe.client.get_list` onto its own session-scoped endpoint, so that
    // is what the stub names now.
    let failures = 0
    await page.route('**/api/method/helixhr.api.get_my_requests*', (route) => {
      failures += 1
      return route.fulfill({
        status: 500,
        contentType: 'application/json',
        body: JSON.stringify({ exception: 'Exception: seeded failure' }),
      })
    })

    await page.goto('/helixhr/requests')

    const region = page.locator('[data-async-state^="requests-list"]')
    await expect(region).toHaveAttribute('data-async-state', 'requests-list:unavailable')
    await expect(page.getByText("We couldn't load this")).toBeVisible()
    await expect(page.getByText('No requests yet')).toHaveCount(0)

    // One bounded retry, and it re-issues the request rather than reloading
    // the app (P2-R25).
    const before = failures
    await page.getByRole('button', { name: 'Retry' }).click()
    await expect.poll(() => failures).toBeGreaterThan(before)
  })

  test('a successful empty response is a task-specific empty state with an action', async ({
    page,
  }) => {
    await page.route('**/api/method/helixhr.api.get_my_requests*', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ message: { requests: [], total: 0, limit: 20 } }),
      }),
    )

    await page.goto('/helixhr/requests')

    await expect(page.locator('[data-async-state="requests-list:empty"]')).toBeVisible()
    await expect(page.getByText('No requests yet')).toBeVisible()
    // Every empty state names the next action (docs/design-system.md).
    await expect(
      page.locator('[data-async-state="requests-list:empty"]').getByRole('button', {
        name: 'Send your first request',
      }),
    ).toBeVisible()
  })

  test('a pending request shows a sized skeleton, not a blank region', async ({ page }) => {
    let release: () => void = () => {}
    const held = new Promise<void>((resolve) => {
      release = resolve
    })
    await page.route('**/api/method/helixhr.api.get_my_requests*', async (route) => {
      await held
      return route.continue()
    })

    await page.goto('/helixhr/requests', { waitUntil: 'commit' })

    const region = page.locator('[data-async-state="requests-list:pending"]')
    await expect(region).toBeVisible()
    await expect(region).toHaveAttribute('aria-busy', 'true')
    await expect(region.getByRole('status')).toHaveText(/Loading requests list/)
    // "Sized" is the load-bearing word: an unsized skeleton is what produced
    // the U0 baseline's 0.8431 CLS.
    const height = await region.evaluate((node) => node.getBoundingClientRect().height)
    expect(height).toBeGreaterThan(100)

    release()
    await expect(page.locator('[data-async-state^="requests-list"]')).not.toHaveAttribute(
      'data-async-state',
      'requests-list:pending',
    )
  })

  // ── Scenario 2 ────────────────────────────────────────────────────────
  test('no page scrolls in two dimensions at 320px reflow or 360px mobile', async ({ page }) => {
    for (const width of [320, 360]) {
      await page.setViewportSize({ width, height: 720 })
      for (const route of ROUTES) {
        await page.goto(route)
        await page.waitForLoadState('networkidle')
        expect(await horizontalOverflow(page), `${route} at ${width}px`).toBe(0)
      }
    }
  })

  test("a page's sticky action bar clears the fixed tab bar at 360px", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 720 })
    // Profile rather than Timesheet: every employee has an editable field, so
    // the bar is reachable without depending on which workflow state this
    // site's current week happens to be in. The editable fields live on the
    // Contact tab (plan 2026-09-29-001).
    await page.goto('/helixhr/profile/contact')
    await page.waitForLoadState('networkidle')
    // A value this run has not used, so the bar is genuinely dirty. Nothing
    // is saved -- the check is about where the bar sits, not what it writes.
    await page
      .getByTestId('profile-editable-cell_number')
      .getByLabel('Mobile')
      .fill(`+1-555-${String(Date.now() % 10000).padStart(4, '0')}`)

    const bar = page.locator('.action-bar')
    await expect(bar).toBeVisible()
    const save = page.getByTestId('profile-save-bar').getByRole('button', { name: 'Save' })
    const action = await save.boundingBox()
    const tabBar = await page.locator('nav[aria-label="Main"]').last().boundingBox()
    expect(action).not.toBeNull()
    expect(tabBar).not.toBeNull()
    // The whole control sits above the bar's top edge, not merely somewhere
    // on the page: `sticky bottom-0` put Timesheet's Submit underneath it.
    expect(action!.y + action!.height).toBeLessThanOrEqual(tabBar!.y + 1)
  })

  // ── Scenario 3 ────────────────────────────────────────────────────────
  test('navigation switches once, at 1024px, and content keeps its intended width', async ({
    page,
  }) => {
    const sideNav = page.locator('aside nav[aria-label="Main"]')
    const tabBar = page.locator('div > nav[aria-label="Main"]')

    for (const width of [768, 1024, 1440]) {
      await page.setViewportSize({ width, height: 900 })
      await page.goto('/helixhr/leave')
      await page.waitForLoadState('networkidle')

      if (width >= 1024) {
        await expect(sideNav).toBeVisible()
        await expect(tabBar).toBeHidden()
      } else {
        await expect(sideNav).toBeHidden()
        await expect(tabBar).toBeVisible()
      }
      expect(await horizontalOverflow(page), `overflow at ${width}px`).toBe(0)

      // Capped rather than stretched: a form that runs the full 1440px is
      // unreadable, which is what `max-w-5xl` on <main> prevents.
      const main = await page.locator('main').boundingBox()
      expect(main!.width).toBeLessThanOrEqual(1024)
    }
  })

  test('200% text zoom does not create horizontal scroll', async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 720 })
    // Doubling the root font size is the deterministic stand-in for a browser
    // text-size setting. Text sizes are rem (tailwind.config.cjs, index.css),
    // so this really enlarges text; the next test pins that down.
    await page.addInitScript(() => {
      document.addEventListener('DOMContentLoaded', () => {
        document.documentElement.style.fontSize = '32px'
      })
    })
    for (const route of [
      '/helixhr/',
      '/helixhr/leave',
      '/helixhr/profile',
      // Phase 3: three number-heavy pages, which is where doubled text runs
      // out of room first.
      '/helixhr/payslips',
      '/helixhr/holidays',
      '/helixhr/directory',
    ]) {
      await page.goto(route)
      await page.waitForLoadState('networkidle')
      // A page still showing its loading skeleton is not the page to measure.
      await expect(page.locator('[aria-busy="true"]')).toHaveCount(0)
      expect(await horizontalOverflow(page), `${route} at 200% text`).toBe(0)
    }
  })

  // ── Scenario 4 ────────────────────────────────────────────────────────
  test('200% text leaves no clipped text on Roster or Timesheet', async ({ page }) => {
    await expectNoClipsAtDoubleText(page, ['/helixhr/roster', '/helixhr/timesheet'])
  })

  test('text follows the root font size, and is unchanged at the default', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    await page.goto('/helixhr/')
    await page.waitForLoadState('networkidle')

    // frappe-ui's px sizes at the 16px default; the rem tuples must land on
    // the same numbers, then double with the root.
    const sizes: Record<string, number> = {
      'text-xs': 12,
      'text-sm': 13,
      'text-base': 14,
      'text-lg': 16,
      'text-xl': 18,
      'text-2xl': 20,
      'text-3xl': 24,
      'type-display': 40,
      'type-page-title': 26,
      'type-section': 18,
      label: 11,
    }
    const read = () =>
      page.evaluate((classes) => {
        const out: Record<string, number> = {}
        for (const name of classes) {
          const probe = document.createElement('span')
          probe.className = name
          document.body.append(probe)
          out[name] = parseFloat(getComputedStyle(probe).fontSize)
          probe.remove()
        }
        out.h1 = parseFloat(getComputedStyle(document.querySelector('h1')!).fontSize)
        return out
      }, Object.keys(sizes))

    const atDefault = await read()
    for (const [name, px] of Object.entries(sizes)) expect(atDefault[name], name).toBe(px)
    expect(atDefault.h1).toBe(26)

    await page.evaluate(() => {
      document.documentElement.style.fontSize = '32px'
    })
    const atDouble = await read()
    for (const [name, px] of Object.entries(sizes)) expect(atDouble[name], name).toBe(px * 2)
    expect(atDouble.h1).toBe(52)
  })

  test('an overlay traps focus, closes with Escape, and gives focus back', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    await page.goto('/helixhr/')
    await page.waitForLoadState('networkidle')

    const more = page.getByRole('button', { name: 'More' })
    await more.focus()
    await page.keyboard.press('Enter')

    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible()
    // Focus is inside the overlay, not left behind on the page underneath.
    await expect
      .poll(() => dialog.evaluate((node) => node.contains(document.activeElement)))
      .toBe(true)

    // The sheet covers the tab bar rather than sliding behind it: the tab bar
    // is `z-10` and its own stacking context, so the overlay needs a value of
    // its own (index.css).
    const overlayZ = await page
      .locator('.dialog-overlay')
      .evaluate((node) => Number(getComputedStyle(node).zIndex))
    expect(overlayZ).toBeGreaterThan(10)

    await page.keyboard.press('Escape')
    await expect(dialog).toBeHidden()
    await expect(more).toBeFocused()
  })

  test('the More sheet marks the route you are standing on', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    await page.goto('/helixhr/documents')
    await page.waitForLoadState('networkidle')

    const more = page.getByRole('button', { name: 'More' })
    // The tab itself is lit, so five unlit tabs never claim you are nowhere.
    await expect(more).toHaveAttribute('aria-current', 'page')

    await more.click()
    const dialog = page.getByRole('dialog')
    await expect(dialog.getByRole('link', { name: 'Documents' })).toHaveAttribute(
      'aria-current',
      'page',
    )
    await expect(dialog.getByRole('link', { name: 'Profile' })).not.toHaveAttribute(
      'aria-current',
      'page',
    )
  })

  // ── Scenario 5 ────────────────────────────────────────────────────────
  test('every control is at least 44px tall under a coarse pointer', async ({ browser }) => {
    const context = await browser.newContext({
      storageState: 'tests/.auth/employee.json',
      viewport: { width: 390, height: 844 },
      hasTouch: true,
      isMobile: true,
    })
    const page = await context.newPage()
    const findings = await undersizedControls(page, ROUTES)
    await context.close()
    expect(findings, findings.join('\n')).toEqual([])
  })

  // WCAG 1.4.3 / 1.4.11, read off computed style. A probe element carries the
  // class a rule targets, so the ratio is measured on the shipped stylesheet
  // whatever this site's data happens to show.
  test('the colours index.css owns clear their contrast floors', async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 })
    await page.goto('/helixhr/profile/contact')
    const mobile = page.getByTestId('profile-editable-cell_number').getByLabel('Mobile')
    await expect(mobile).toBeVisible()

    const ratios = await page.evaluate(() => {
      const channels = (css: string) => (css.match(/[\d.]+/g) || []).map(Number)
      const luminance = (css: string) => {
        const [r, g, b] = channels(css).slice(0, 3).map((value) => {
          const unit = value / 255
          return unit <= 0.03928 ? unit / 12.92 : ((unit + 0.055) / 1.055) ** 2.4
        })
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
      }
      const ratio = (a: string, b: string) => {
        const [high, low] = [luminance(a), luminance(b)].sort((x, y) => y - x)
        return (high + 0.05) / (low + 0.05)
      }
      /** The first ancestor background that is actually painted. */
      const groundOf = (node: Element) => {
        for (let up: Element | null = node.parentElement; up; up = up.parentElement) {
          const colour = getComputedStyle(up).backgroundColor
          if (channels(colour).length < 4 || channels(colour)[3] === 1) return colour
        }
        return 'rgb(255, 255, 255)'
      }
      const probe = (html: string) => {
        const holder = document.createElement('div')
        holder.innerHTML = html
        document.body.append(holder)
        return holder.firstElementChild as HTMLElement
      }

      const input = document.querySelector('[data-testid="profile-editable-cell_number"] input') as HTMLElement
      const tile = probe('<div class="date-tile"><span class="date-tile-month">Mar</span></div>')
        .firstElementChild as HTMLElement
      const placeholder = probe(
        '<input class="bg-surface-gray-2 placeholder-ink-gray-4" placeholder="Reason">',
      )
      const hover = probe('<input class="bg-surface-gray-3 placeholder-ink-gray-4" placeholder="Reason">')
      return {
        border: ratio(getComputedStyle(input).borderTopColor, groundOf(input)),
        tileMonth: ratio(getComputedStyle(tile).color, getComputedStyle(tile.parentElement!).backgroundColor),
        placeholder: ratio(getComputedStyle(placeholder, '::placeholder').color, getComputedStyle(placeholder).backgroundColor),
        placeholderHover: ratio(getComputedStyle(hover, '::placeholder').color, getComputedStyle(hover).backgroundColor),
      }
    })
    expect(ratios.border, 'input border against its card').toBeGreaterThanOrEqual(3)
    expect(ratios.tileMonth, 'date tile month').toBeGreaterThanOrEqual(4.5)
    expect(ratios.placeholder, 'placeholder on a subtle input').toBeGreaterThanOrEqual(4.5)
    expect(ratios.placeholderHover, 'placeholder on a hovered subtle input').toBeGreaterThanOrEqual(4.5)
  })

  test('an iPhone-sized message box grows with its text where the browser can size it', async ({ page, browserName }) => {
    test.skip(browserName !== 'chromium', 'field-sizing is not in WebKit or Firefox yet; those keep their rows')
    await page.setViewportSize({ width: 390, height: 844 })
    await page.goto('/helixhr/leave')
    await page.getByRole('button', { name: 'Ask for leave' }).click()
    const reason = page.getByRole('dialog').getByLabel('Reason')
    await expect(reason).toBeVisible()
    const before = (await reason.boundingBox())!.height
    await reason.fill(Array.from({ length: 12 }, (_, line) => `Line ${line + 1} of a long reason`).join('\n'))
    expect((await reason.boundingBox())!.height).toBeGreaterThan(before)
  })

  test('status is carried by words, not only by colour', async ({ page }) => {
    await page.goto('/helixhr/leave')
    await page.waitForLoadState('networkidle')

    const badges = page.locator('[data-status]')
    const count = await badges.count()
    test.skip(count === 0, 'no leave on this site to read a status from')
    // Frappe vocabulary the portal never says out loud (P2-R5). "Rejected"
    // was on this list until P4-R21, which admits it deliberately: leave now
    // has a *terminal* rejection distinct from a send-back, and the copy
    // table gains the word rather than the screen paraphrasing a final no
    // into something recoverable-sounding. "Open" and "Cancelled" are still
    // Frappe's words -- the portal says "Waiting" and "Withdrawn".
    const FRAPPE_ONLY = ['Open', 'Cancelled']
    for (let index = 0; index < Math.min(count, 10); index += 1) {
      // The plain sentence, never the raw Frappe value, and never an empty
      // pill whose only content is a hue.
      const text = (await badges.nth(index).innerText()).trim()
      expect(text.length).toBeGreaterThan(0)
      expect(FRAPPE_ONLY, `badge read "${text}"`).not.toContain(text)
    }
  })

  // ── Scenario 6 ────────────────────────────────────────────────────────
  test('reduced motion stops the pulse but keeps the loading region legible', async ({
    browser,
  }) => {
    const context = await browser.newContext({
      storageState: 'tests/.auth/employee.json',
      reducedMotion: 'reduce',
    })
    const page = await context.newPage()
    let release: () => void = () => {}
    const held = new Promise<void>((resolve) => {
      release = resolve
    })
    await page.route('**/api/method/helixhr.api.get_my_requests*', async (route) => {
      await held
      return route.continue()
    })

    await page.goto('/helixhr/requests', { waitUntil: 'commit' })
    const style = await heldSkeletonStyle(page, 'requests-list')
    // The blanket reduced-motion rule would otherwise freeze the pulse at
    // whatever opacity one iteration lands on; index.css pins it to a legible
    // resting tint instead.
    expect(parseFloat(style.duration)).toBeLessThan(0.05)
    expect(parseFloat(style.opacity)).toBe(1)
    // And the caption still says what is happening, which is the part a
    // stopped animation cannot carry. Scoped to the region: the search hint
    // is a second, always-rendered status region on this page.
    const region = page.locator('[data-async-state="requests-list:pending"]')
    await expect(region).toHaveAttribute('aria-busy', 'true')
    await expect(region.getByRole('status')).toHaveText(/Loading requests list/)

    // And the other skeleton shape, on a phase 3 anchored block: 'field'
    // draws its pulse on `bg-field/10` rather than `bg-surface-gray-2`, so
    // the resting tint is a second rule and needs its own reading.
    let releaseSlips: () => void = () => {}
    const heldSlips = new Promise<void>((resolve) => {
      releaseSlips = resolve
    })
    await page.route('**/api/method/helixhr.api.get_my_payslips*', async (route) => {
      await heldSlips
      return route.continue()
    })
    await page.goto('/helixhr/payslips', { waitUntil: 'commit' })
    const fieldStyle = await heldSkeletonStyle(page, 'payslip-latest')
    expect(parseFloat(fieldStyle.duration)).toBeLessThan(0.05)
    expect(parseFloat(fieldStyle.opacity)).toBe(1)

    release()
    releaseSlips()
    await context.close()
  })

  // ── Scenario 7 ────────────────────────────────────────────────────────
  test('the production build makes no Google Fonts request (P2-R24)', async ({ browser }) => {
    const context = await browser.newContext({ storageState: 'tests/.auth/employee.json' })
    const page = await context.newPage()
    const remote: string[] = []
    page.on('request', (request) => {
      const url = request.url()
      if (/fonts\.googleapis\.com|fonts\.gstatic\.com/.test(url)) remote.push(url)
    })

    await page.goto('/helixhr/')
    await page.waitForLoadState('networkidle')

    expect(remote, remote.join('\n')).toEqual([])
    // And the family is genuinely in use, so "no request" cannot be passing
    // because the font silently stopped loading.
    const family = await page
      .locator('h1')
      .first()
      .evaluate((node) => getComputedStyle(node).fontFamily)
    expect(family).toContain('Archivo')
    await context.close()
  })

  // P2-U3 / P2-R1, P2-R2. The home page was the last screen still drawing its
  // own cards: its rail and its Celebrating card were `.surface-card` while
  // the queue rows, the empty state and the quick-actions bar restated the
  // same surface by hand at 16px. This is the check that keeps them one
  // surface, at the desktop width and at the phone stack.
  test('every home-page card is drawn by the shared surface (R1, R2, R6)', async ({ page }) => {
    for (const width of [1280, 360]) {
      await page.setViewportSize({ width, height: 900 })
      await page.goto('/helixhr/')
      await page.waitForLoadState('networkidle')
      const findings = await cardSurfaceFindings(page)
      expect(findings, `at ${width}px:\n${findings.join('\n')}`).toEqual([])
    }
  })

  // The queue row is its own card shape, and the seeded home page renders an
  // empty queue -- so the check above passes over that shape without ever
  // seeing it. This is the same guard against a dashboard this test controls,
  // which is the only way the queue row is guaranteed to be on the page.
  test('a rendered queue row is drawn by the shared surface (R1, R2)', async ({ page }) => {
    await page.route('**/api/method/helixhr.api.get_dashboard*', async (route) => {
      const response = await route.fetch()
      const body = await response.json()
      body.message.needs_you = {
        items: [
          {
            id: 'surface-check:queue-row',
            kind: 'leave',
            tone: 'action',
            title: 'A row the surface check needs on the page',
            detail: 'Quoted inline, the way a real row carries its reason',
            date: body.message.needs_you?.items?.[0]?.date || null,
            day: null,
            age_days: null,
            action: 'Review',
            to: '/leave',
          },
        ],
        more: 0,
        waiting: [
          {
            id: 'surface-check:waiting-row',
            kind: 'leave',
            tone: 'muted',
            title: 'The quieter row the surface check also needs',
            detail: null,
            date: body.message.needs_you?.items?.[0]?.date || null,
            day: null,
            age_days: null,
            to: '/leave',
          },
        ],
      }
      await route.fulfill({ response, json: body })
    })

    await page.goto('/helixhr/')
    await page.waitForLoadState('networkidle')

    // Without these the guard could pass on a page where the rows never
    // rendered -- which is exactly what it did before this test existed.
    await expect(page.locator('li[data-kind="leave"]').first()).toBeVisible()
    await expect(
      page.getByRole('link', { name: /quieter row the surface check also needs/ }),
    ).toBeVisible()

    const findings = await cardSurfaceFindings(page)
    expect(findings, findings.join('\n')).toEqual([])
  })

  // P4-U8. A month with a dozen people in it is the case that broke the old
  // layout: one unbounded card put several hundred pixels of height into a
  // grid row, and that height became dead paper beside the queue because
  // "Start something" was measured from the bottom of the row. The band now
  // lives outside the grid and holds five rows per card, so headcount can no
  // longer move anything else on the page.
  test('a dozen celebrations do not grow the page (P4-U8)', async ({ page }) => {
    const person = (name, initials, day, years) => ({
      employee: `surface-check:${name}`,
      employee_name: name,
      initials,
      day,
      month: 9,
      is_today: false,
      ...(years ? { years } : {}),
    })
    const birthdays = ['Ana One', 'Bo Two', 'Cy Three', 'Di Four', 'Eve Five', 'Fay Six'].map(
      (name, i) => person(name, name.slice(0, 2).toUpperCase(), i + 1),
    )
    const anniversaries = ['Gil Seven', 'Hal Eight', 'Ivy Nine', 'Jo Ten', 'Kim Eleven', 'Lou Twelve'].map(
      (name, i) => person(name, name.slice(0, 2).toUpperCase(), i + 1, i + 1),
    )

    await page.route('**/api/method/helixhr.api.get_dashboard*', async (route) => {
      const response = await route.fetch()
      const body = await response.json()
      body.message.celebrations = { birthdays, anniversaries }
      await route.fulfill({ response, json: body })
    })

    await page.goto('/helixhr/')
    await page.waitForLoadState('networkidle')

    const band = page.locator('[aria-labelledby="celebrations-heading"]')
    await expect(band).toBeVisible()
    expect(await band.locator('li').count(), 'twelve people, no cap applied').toBe(10)

    // The cap is the geometry guarantee, so it is asserted, not assumed.
    const cards = band.locator('section.surface-card')
    expect(await cards.count(), 'one card per group').toBe(2)
    for (const card of await cards.all()) {
      expect(await card.locator('li').count(), 'five rows before disclosure').toBe(5)
    }

    // The band is not inside the grid that holds the queue and the rail: that
    // is what stops a busy month from pushing anything down the page.
    expect(
      await page.locator('div.lg\\:grid-cols-3 [aria-labelledby="celebrations-heading"]').count(),
      'the band is outside the two-column grid',
    ).toBe(0)

    // And the one control works, in place, with no round trip. Each card is
    // addressed by its own label: both buttons share the accessible name
    // "Show all 6", so an unscoped locator is ambiguous.
    const birthdayCard = band.locator('section[aria-labelledby="celebrations-birthdays"]')
    const anniversaryCard = band.locator('section[aria-labelledby="celebrations-anniversaries"]')

    const disclosure = birthdayCard.getByRole('button')
    await expect(disclosure).toHaveAttribute('aria-expanded', 'false')
    await expect(disclosure).toHaveText('Show all 6')
    await disclosure.click()
    await expect(disclosure).toHaveAttribute('aria-expanded', 'true')
    await expect(disclosure).toHaveText('Show fewer')
    expect(await birthdayCard.locator('li').count(), 'the disclosure revealed the rest').toBe(6)
    expect(await band.locator('li').count(), 'only the expanded card grew').toBe(11)

    await anniversaryCard.getByRole('button').click()
    expect(
      await band.locator('li').count(),
      'the two cards disclose independently',
    ).toBe(12)
  })
})

// P3-U9. The manager half of the same foundation. `/team` is a manager
// surface -- the server refuses it for an employee identity -- so it cannot
// join the employee sweep above and gets the same four checks here: the 44px
// floor under a coarse pointer, no second scrollbar from 320px to 1440px,
// 200% text, and the reduced-motion resting tint.
test.describe('manager', () => {
  test.beforeEach(async ({}, testInfo) => {
    test.skip(testInfo.project.name !== 'manager', 'manager-only routes')
  })

  test('every control on a manager route is at least 44px tall under a coarse pointer', async ({
    browser,
  }) => {
    const context = await browser.newContext({
      storageState: 'tests/.auth/manager.json',
      viewport: { width: 390, height: 844 },
      hasTouch: true,
      isMobile: true,
    })
    const page = await context.newPage()
    const findings = await undersizedControls(page, MANAGER_ROUTES)
    await context.close()
    expect(findings, findings.join('\n')).toEqual([])
  })

  test('a manager route scrolls in one dimension from 320px to 1440px', async ({ page }) => {
    for (const width of [320, 360, 768, 1024, 1440]) {
      await page.setViewportSize({ width, height: 900 })
      for (const route of MANAGER_ROUTES) {
        await page.goto(route)
        await page.waitForLoadState('networkidle')
        expect(await horizontalOverflow(page), `${route} at ${width}px`).toBe(0)
      }
    }
  })

  // The rail changes shape per user -- a manager with no leave allocated sees
  // a rail row with no figure at all -- so the surface rule is checked under
  // the manager identity too, not only the employee one.
  test('a manager home page draws its cards on the same surface (R1, R2)', async ({ page }) => {
    await page.goto('/helixhr/')
    await page.waitForLoadState('networkidle')
    const findings = await cardSurfaceFindings(page)
    expect(findings, findings.join('\n')).toEqual([])
  })

  test('200% text zoom does not create horizontal scroll on a manager route', async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 720 })
    await page.addInitScript(() => {
      document.addEventListener('DOMContentLoaded', () => {
        document.documentElement.style.fontSize = '32px'
      })
    })
    for (const route of MANAGER_ROUTES) {
      await page.goto(route)
      await page.waitForLoadState('networkidle')
      // A page still showing its loading skeleton is not the page to measure.
      await expect(page.locator('[aria-busy="true"]')).toHaveCount(0)
      expect(await horizontalOverflow(page), `${route} at 200% text`).toBe(0)
    }
  })

  test('200% text leaves no clipped text on Team, Roster or Approvals', async ({ page }) => {
    await expectNoClipsAtDoubleText(page, [
      '/helixhr/team',
      '/helixhr/roster',
      '/helixhr/approvals',
    ])
  })

  test('reduced motion stops the pulse on the team week too', async ({ browser }) => {
    const context = await browser.newContext({
      storageState: 'tests/.auth/manager.json',
      reducedMotion: 'reduce',
    })
    const page = await context.newPage()
    let release: () => void = () => {}
    const held = new Promise<void>((resolve) => {
      release = resolve
    })
    await page.route('**/api/method/helixhr.api.get_my_team_week*', async (route) => {
      await held
      return route.continue()
    })

    await page.goto('/helixhr/team', { waitUntil: 'commit' })
    const style = await heldSkeletonStyle(page, 'team')
    expect(parseFloat(style.duration)).toBeLessThan(0.05)
    expect(parseFloat(style.opacity)).toBe(1)
    await expect(page.locator('[data-async-state="team:pending"]')).toHaveAttribute(
      'aria-busy',
      'true',
    )

    release()
    await context.close()
  })
})

// HR sees an "Open Desk" link in the phone app bar, which is the widest the
// bar gets: at 200% text it has to wrap rather than push the page sideways.
test.describe('hr app bar', () => {
  test.beforeEach(async ({}, testInfo) => {
    test.skip(testInfo.project.name !== 'employee', 'run once, as HR, from the employee project')
  })

  test('200% text wraps the phone app bar and leaves no clipped text for HR', async ({
    browser,
  }) => {
    const context = await browser.newContext({ storageState: 'tests/.auth/hr.json' })
    const page = await context.newPage()
    await expectNoClipsAtDoubleText(page, ['/helixhr/approvals', '/helixhr/roster'], [360])
    await context.close()
  })
})

// Plan 2026-10-17-001 U14 (R17; EP-13, ED-15). One header-action convention:
// the page's create action is the brand solid Button in PageHeader's actions
// slot, on every page that has one -- Attendance's white pill was the outlier.
test.describe('page header actions', () => {
  test.beforeEach(async ({}, testInfo) => {
    test.skip(!testInfo.project.name.startsWith('employee'), 'employee routes')
  })

  test("every page's primary create action is the brand solid Button in the header", async ({
    page,
  }) => {
    for (const [route, name] of [
      ['/helixhr/leave', 'Ask for leave'],
      ['/helixhr/requests', 'New request'],
      ['/helixhr/attendance', 'Fix a day'],
    ]) {
      await page.goto(route)
      const action = page.locator('[data-slot="page-actions"]').getByRole('button', { name })
      await expect(action, route).toBeVisible()
      // blue-500 is the Signal brand green (#1E6F53), white on it 6.08.
      await expect(action, route).toHaveCSS('background-color', 'rgb(30, 111, 83)')
      await expect(action, route).toHaveCSS('color', 'rgb(255, 255, 255)')
    }
  })
})

// Plan 2026-10-17-001 U14 (R18). The toast is triggered by a real flow: an
// HR Manager exports a report, and the export is answered "Queued" (stubbed
// at the network, since a genuinely large export is not a fixture), which
// the export menu reports through `notify`. The poll of "My exports" then
// answers Failed for the error tone. No debug hook ships in the build.
const HR_STATE = 'tests/.auth/hr.json'
const LEDGER_URL = '/helixhr/reports/leave_ledger?from_date=2000-01-01&to_date=2100-01-01'
const QUEUED = "This export is large, so it's being prepared."
const FAILED = 'Leave ledger export failed. Try again.'

/** Answer Export with "Queued". With `then: 'Failed'`, the first poll of My
 * exports says Running and every later one Failed (the poll is 5s). */
async function stubQueuedExport(page: Page, then?: 'Failed') {
  await page.route('**/api/method/helixhr.api.request_export', (route) =>
    route.fulfill({ json: { message: { status: 'Queued' } } }),
  )
  let polls = 0
  await page.route('**/api/method/helixhr.api.list_my_exports*', (route) => {
    polls += 1
    const row = {
      name: 'u14-export',
      report_label: 'Leave ledger',
      format: 'csv',
      status: polls === 1 ? 'Running' : then,
      row_count: 0,
      expires_on: null,
    }
    return route.fulfill({ json: { message: then ? [row] : [] } })
  })
}

async function exportCsv(page: Page) {
  await page.goto(LEDGER_URL)
  await expect(page.getByRole('heading', { name: 'Leave ledger', exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Export', exact: true }).click()
  await page.getByRole('button', { name: /CSV/ }).click()
}

async function coarsePhone(browser: Browser) {
  return browser.newContext({
    storageState: HR_STATE,
    viewport: { width: 360, height: 720 },
    hasTouch: true,
    isMobile: true,
  })
}

const focusInToaster = (page: Page) =>
  page.evaluate(() => !!document.activeElement?.closest('[data-testid="toaster"]'))

test.describe('toast', () => {
  test.beforeEach(async ({}, testInfo) => {
    // Signs in as HR itself; once per run is enough, on desktop Chromium
    // with a coarse-pointer context of its own.
    test.skip(testInfo.project.name !== 'employee', 'run once, as HR, from the employee project')
  })

  test('a success toast at 360px is polite, keeps focus, clears the tab bar and leaves on its own', async ({
    browser,
  }) => {
    const context = await coarsePhone(browser)
    const page = await context.newPage()
    await stubQueuedExport(page)
    await exportCsv(page)

    const toast = page.getByTestId('toast')
    await expect(toast).toContainText(QUEUED)
    await expect(toast).toHaveAttribute('data-tone', 'success')
    const polite = page.locator('[data-toast-live="polite"]')
    await expect(polite).toHaveAttribute('aria-live', 'polite')
    await expect(polite).toContainText(QUEUED)
    expect(await focusInToaster(page), 'a toast never takes focus').toBe(false)

    const box = await toast.boundingBox()
    const tabBar = await page.locator('nav[data-toast-clear]').boundingBox()
    expect(box!.y + box!.height, 'the toast sits above the tab bar').toBeLessThanOrEqual(tabBar!.y)
    // What the toast adds to the page is 44px under a thumb. The rest of
    // /reports is not in the employee sweep above; this checks the toast.
    const small = await undersizedOnPage(page, '[data-testid="toaster"]')
    expect(small, small.join('\n')).toEqual([])
    await expect(toast.getByRole('button', { name: 'Dismiss' })).toBeVisible()

    // About 4s, then gone without a tap.
    await expect(toast).toHaveCount(0, { timeout: 8_000 })
    await context.close()
  })

  test('an error toast persists past 6s, clears an action bar, and goes when dismissed', async ({
    browser,
  }) => {
    test.setTimeout(60_000)
    const context = await coarsePhone(browser)
    const page = await context.newPage()
    await stubQueuedExport(page, 'Failed')
    await exportCsv(page)

    const error = page.getByTestId('toast').filter({ hasText: FAILED })
    await expect(error).toBeVisible({ timeout: 15_000 })
    await expect(error).toHaveAttribute('data-tone', 'error')
    await expect(page.locator('[data-toast-live="assertive"]')).toContainText(FAILED)
    expect(await focusInToaster(page)).toBe(false)

    await page.waitForTimeout(6_500)
    await expect(error, 'an error waits to be dismissed').toBeVisible()

    // Client-side, so the toast survives: More -> Profile -> Contact, and a
    // changed field raises the page's sticky action bar under it.
    await page.getByRole('button', { name: 'More' }).click()
    await page.getByRole('dialog').getByRole('link', { name: 'Profile' }).click()
    await page.getByTestId('profile-tab-contact').click()
    await page
      .getByTestId('profile-editable-cell_number')
      .getByLabel('Mobile')
      .fill(`+1-555-${String(Date.now() % 10000).padStart(4, '0')}`)
    const bar = page.locator('.action-bar')
    await expect(bar).toBeVisible()
    await expect(error).toBeVisible()
    await expect
      .poll(async () => {
        const toastBox = await error.boundingBox()
        const barBox = await bar.boundingBox()
        return toastBox!.y + toastBox!.height <= barBox!.y
      }, { message: 'the toast sits above the action bar' })
      .toBe(true)

    await error.getByRole('button', { name: 'Dismiss' }).click()
    await expect(error).toHaveCount(0)
    await context.close()
  })

  test('a toast raised over an open sheet is announced and dismissed without closing it', async ({
    browser,
  }) => {
    test.setTimeout(60_000)
    const context = await coarsePhone(browser)
    const page = await context.newPage()
    await stubQueuedExport(page, 'Failed')
    await exportCsv(page)
    await expect(page.getByTestId('toast').filter({ hasText: QUEUED })).toBeVisible()

    // Open the More sheet before the next poll answers Failed.
    await page.getByRole('button', { name: 'More' }).click()
    const sheet = page.getByRole('dialog')
    await expect(sheet).toBeVisible()

    const error = page.getByTestId('toast').filter({ hasText: FAILED })
    await expect(error).toBeVisible({ timeout: 15_000 })
    const assertive = page.locator('[data-toast-live="assertive"]')
    await expect(assertive).toContainText(FAILED)
    // The modal hides the page from assistive tech; the live region is the
    // one thing it must leave exposed, or the message is never spoken.
    expect(
      await assertive.evaluate((node) => !!node.closest('[aria-hidden="true"]')),
      'the live region is inside an aria-hidden subtree',
    ).toBe(false)
    expect(await focusInToaster(page)).toBe(false)

    await error.getByRole('button', { name: 'Dismiss' }).click()
    await expect(error).toHaveCount(0)
    await expect(sheet, 'dismissing the toast left the sheet open').toBeVisible()
    await context.close()
  })
})
