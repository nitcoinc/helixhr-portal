import { describe, expect, it } from 'vitest'
import { isSubmitEnter } from './keys'

describe('isSubmitEnter', () => {
  it('accepts a plain Enter', () => {
    expect(isSubmitEnter({ key: 'Enter', isComposing: false, keyCode: 13 })).toBe(true)
  })

  it('refuses the Enter that confirms an IME composition', () => {
    expect(isSubmitEnter({ key: 'Enter', isComposing: true, keyCode: 13 })).toBe(false)
  })

  it('refuses Safari keyCode 229 after compositionend', () => {
    expect(isSubmitEnter({ key: 'Enter', isComposing: false, keyCode: 229 })).toBe(false)
  })

  it('refuses other keys', () => {
    expect(isSubmitEnter({ key: 'a', isComposing: false, keyCode: 65 })).toBe(false)
  })
})
