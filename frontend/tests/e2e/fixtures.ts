import { test as base, expect, type BrowserContext } from '@playwright/test'

export * from '@playwright/test'

type CspWindow = Window & { __helixhrCspViolation: (detail: string) => void }

// The portal shell is served with a Report-Only Content-Security-Policy
// (helixhr/utils.py). A violation blocks nothing, so nothing else would ever
// notice one: this fixture records every `securitypolicyviolation` event the
// page (and its sandboxed email previews) raises and fails the test that
// caused it. Every spec imports `test` from here instead of Playwright.
// It covers the test's own context and any context the test opens itself
// with `browser.newContext()` or `browser.newPage()`.
export const test = base.extend<{ cspGuard: void }>({
  cspGuard: [
    async ({ browser, context }, use) => {
      const violations: string[] = []
      const guard = async (target: BrowserContext) => {
        // A binding survives navigations, unlike a window-level array.
        await target.exposeFunction('__helixhrCspViolation', (detail: string) => {
          violations.push(detail)
        })
        await target.addInitScript(() => {
          document.addEventListener('securitypolicyviolation', (event) => {
            ;(window as unknown as CspWindow).__helixhrCspViolation(
              `${event.violatedDirective} blocked ${event.blockedURI || 'inline'} at ${event.sourceFile || 'page'}:${event.lineNumber} ${event.sample || ''}`,
            )
          })
        })
      }
      await guard(context)
      const newContext = browser.newContext.bind(browser)
      browser.newContext = async (...args) => {
        const created = await newContext(...args)
        await guard(created)
        return created
      }
      await use()
      browser.newContext = newContext
      expect(violations, 'Content-Security-Policy violations').toEqual([])
    },
    { auto: true },
  ],
})
