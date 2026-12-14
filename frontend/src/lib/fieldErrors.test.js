import { describe, expect, it, vi } from 'vitest'
import { nextTick, reactive } from 'vue'
import { useFieldErrors } from './fieldErrors'

// The vitest environment has no DOM, so the root a form passes to
// `focusFirst` is a small fake whose querySelector returns what the real one
// would: the first match in document order.
const control = () => ({ focus: vi.fn() })

describe('useFieldErrors', () => {
  it('marks a control valid until an error is set', () => {
    const { attrs } = useFieldErrors('doc')
    expect(attrs('url')).toEqual({
      id: 'doc-url',
      'aria-invalid': 'false',
      'aria-describedby': undefined,
    })
  })

  it('aria(field) carries the same state without an id, for controls that own theirs', () => {
    const { aria, set } = useFieldErrors('doc')
    expect(aria('url')).toEqual({ 'aria-invalid': 'false', 'aria-describedby': undefined })
    set('url', 'Add the link.')
    expect(aria('url')).toEqual({ 'aria-invalid': 'true', 'aria-describedby': 'doc-url-error' })
  })

  it('setting an error flips aria-invalid and points describedby at the message id', () => {
    const { attrs, errorId, set, errors } = useFieldErrors('doc')
    set('url', 'Add the link.')
    expect(errors.url).toBe('Add the link.')
    expect(attrs('url')['aria-invalid']).toBe('true')
    expect(attrs('url')['aria-describedby']).toBe('doc-url-error')
    expect(errorId('url')).toBe('doc-url-error')
  })

  it('clear(field) resets one field and leaves the others', () => {
    const { attrs, set, clear, errors } = useFieldErrors('doc')
    set('url', 'Add the link.')
    set('title', 'Add a title.')
    clear('url')
    expect(errors.url).toBeUndefined()
    expect(attrs('url')['aria-invalid']).toBe('false')
    expect(attrs('url')['aria-describedby']).toBeUndefined()
    expect(attrs('title')['aria-invalid']).toBe('true')
  })

  it('counts only fields that have a message, and reset empties them all', () => {
    const { count, set, reset } = useFieldErrors('doc')
    set('url', 'Add the link.')
    set('title', '')
    expect(count.value).toBe(1)
    set('title', 'Add a title.')
    expect(count.value).toBe(2)
    reset()
    expect(count.value).toBe(0)
  })

  it('summary speaks only when more than one field is wrong', () => {
    const { summary, set } = useFieldErrors('doc')
    set('url', 'Add the link.')
    expect(summary.value).toBe('')
    set('title', 'Add a title.')
    expect(summary.value).toBe('2 fields need an answer. They are marked below.')
  })

  it('ensure() sets the message for a falsy value and passes a filled one', () => {
    const { ensure: need, errors } = useFieldErrors('doc')
    expect(need('url', '   ', 'Add the link.')).toBe(false)
    expect(errors.url).toBe('Add the link.')
    expect(need('title', 'Offer letter', 'Add a title.')).toBe(true)
    expect(errors.title).toBeUndefined()
  })

  it('clearOnChange clears a field when its source changes', async () => {
    const form = reactive({ url: '' })
    const { clearOnChange, set, errors } = useFieldErrors('doc')
    clearOnChange('url', () => form.url)
    set('url', 'Add the link.')
    await nextTick()
    expect(errors.url).toBe('Add the link.')
    form.url = 'https://'
    await nextTick()
    expect(errors.url).toBeUndefined()
  })

  it('focusFirst focuses the first invalid control in document order', async () => {
    const first = control()
    const root = { querySelector: vi.fn(() => first) }
    const { focusFirst } = useFieldErrors('doc')
    await focusFirst(root)
    expect(root.querySelector).toHaveBeenCalledWith('[aria-invalid="true"]')
    expect(first.focus).toHaveBeenCalledOnce()
  })

  it('focusFirst does nothing when nothing is invalid', async () => {
    const root = { querySelector: vi.fn(() => null) }
    const { focusFirst } = useFieldErrors('doc')
    await expect(focusFirst(root)).resolves.toBeUndefined()
  })
})
