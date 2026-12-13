import { test as base, expect } from '@playwright/test'

export * from '@playwright/test'

// The portal shell is served with a Report-Only Content-Security-Policy
// (helixhr/utils.py). A violation blocks nothing, so nothing else would ever
// notice one: this fixture records every `securitypolicyviolation` event the
// page (and its sandboxed email previews) raises and fails the test that
// caused it. Every spec imports `test` from here instead of Playwright.
export const test = base.extend<{ cspGuard: void }>({
  cspGuard: [
    async ({ page }, use) => {
      const violations: string[] = []
      // A binding survives navigations, unlike a window-level array.
      await page.exposeFunction('__helixhrCspViolation', (detail: string) => {
        violations.push(detail)
      })
      await page.addInitScript(() => {
        document.addEventListener('securitypolicyviolation', (event) => {
          ;(window as any).__helixhrCspViolation(
            `${event.violatedDirective} blocked ${event.blockedURI || 'inline'} at ${event.sourceFile || 'page'}:${event.lineNumber} ${event.sample || ''}`,
          )
        })
      })
      await use()
      expect(violations, 'Content-Security-Policy violations').toEqual([])
    },
    { auto: true },
  ],
})
