import { describe, expect, it } from 'vitest'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import MaskedValue from './MaskedValue.vue'

const render = (props, attrs = {}) =>
  renderToString(createSSRApp({ render: () => h(MaskedValue, { ...props, ...attrs }) }))

describe('MaskedValue', () => {
  it('hides the bullets from a screen reader and speaks the last four', async () => {
    const html = await render({ value: '••••1234' })
    expect(html).toContain('<span aria-hidden="true">••••1234</span>')
    expect(html).toContain('<span class="sr-only">ending in 1234</span>')
  })

  it('says "hidden" for a mask with nothing after it', async () => {
    expect(await render({ value: '••••' })).toContain('<span class="sr-only">hidden</span>')
  })

  it('prints an unmasked value once, with no spoken copy', async () => {
    const html = await render({ value: 'Not recorded' })
    expect(html).toBe('<span>Not recorded</span>')
  })

  it('keeps the caller class on the outer span', async () => {
    const html = await render({ value: '••••9876' }, { class: 'tabular' })
    expect(html.startsWith('<span class="tabular">')).toBe(true)
  })
})
