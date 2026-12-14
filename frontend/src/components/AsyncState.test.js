import { describe, expect, it, vi } from 'vitest'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import AsyncState from './AsyncState.vue'

// frappe-ui's entry point does not load under vitest, and Button is only
// drawn in the failure states, which these tests do not reach.
vi.mock('frappe-ui', () => ({ Button: { render: () => null } }))

const render = (props) =>
  renderToString(
    createSSRApp({
      render: () =>
        h(AsyncState, { section: 'new-person', empty: false, ...props }, () => h('p', 'The data')),
    }),
  )

describe('AsyncState markup', () => {
  it('keeps the empty status line in the ready state', async () => {
    const html = await render({ loading: false })
    expect(html).toContain('<p class="sr-only" role="status"></p>')
    expect(html).toContain('The data')
    expect(html).not.toContain('aria-busy')
  })

  it('marks the region busy and hides the skeleton while pending', async () => {
    const html = await render({ loading: true })
    expect(html).toMatch(/^<div data-async-state="new-person:pending" aria-busy="true">/)
    expect(html).toContain('<div aria-hidden="true">')
    expect(html).toContain('role="status"></p>')
    expect(html.match(/role="status"/g)).toHaveLength(1)
  })

  it('keeps the status line while the failure alert shows', async () => {
    const html = await render({ error: { exc_type: 'ServerError' } })
    expect(html).toContain('role="alert"')
    expect(html.match(/role="status"/g)).toHaveLength(1)
  })
})
