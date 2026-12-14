import { describe, expect, it } from 'vitest'
import { shallowRef, ref } from 'vue'
import { createDismissable } from './useDismissable'

// Plain objects stand in for elements: `contains` and `focus` are all the
// behaviour reads.
function setup(opened = true) {
  const focused = []
  const inPanel = {}
  const elsewhere = {}
  const trigger = { contains: (other) => other === trigger, focus: () => focused.push('trigger') }
  const panel = { contains: (other) => other === inPanel, focus: () => focused.push('panel') }
  const open = ref(opened)
  const dismissable = createDismissable(open, { trigger: shallowRef(trigger), panel: shallowRef(panel) })
  return { dismissable, open, trigger, inPanel, elsewhere, focused }
}

describe('createDismissable', () => {
  it('closes on Escape from inside the panel and focuses the trigger', () => {
    const { dismissable, open, inPanel, focused } = setup()
    dismissable.onKeydown({ key: 'Escape', target: inPanel })
    expect(open.value).toBe(false)
    expect(focused).toEqual(['trigger'])
  })

  it('closes on Escape from the trigger itself', () => {
    const { dismissable, open, trigger } = setup()
    dismissable.onKeydown({ key: 'Escape', target: trigger })
    expect(open.value).toBe(false)
  })

  it('closes on Escape while focus is on <body>, as after a click in Safari', () => {
    const { dismissable, open } = setup()
    dismissable.onKeydown({ key: 'Escape', target: { tagName: 'BODY' } })
    expect(open.value).toBe(false)
  })

  it('ignores Escape from elsewhere on the page', () => {
    const { dismissable, open, elsewhere, focused } = setup()
    dismissable.onKeydown({ key: 'Escape', target: elsewhere })
    expect(open.value).toBe(true)
    expect(focused).toEqual([])
  })

  it('ignores other keys, and does nothing while closed', () => {
    const shown = setup()
    shown.dismissable.onKeydown({ key: 'ArrowDown', target: shown.inPanel })
    expect(shown.open.value).toBe(true)
    const hidden = setup(false)
    hidden.dismissable.onKeydown({ key: 'Escape', target: hidden.inPanel })
    expect(hidden.focused).toEqual([])
  })

  it('closes when focus moves outside, without stealing it back', () => {
    const { dismissable, open, elsewhere, focused } = setup()
    dismissable.onFocusin({ target: elsewhere })
    expect(open.value).toBe(false)
    expect(focused).toEqual([])
  })

  it('stays open while focus moves between the trigger and the panel', () => {
    const { dismissable, open, trigger, inPanel } = setup()
    dismissable.onFocusin({ target: inPanel })
    dismissable.onFocusin({ target: trigger })
    expect(open.value).toBe(true)
  })

  it('close(true) refocuses the trigger before hiding; close() does not', () => {
    const plain = setup()
    plain.dismissable.close()
    expect(plain.open.value).toBe(false)
    expect(plain.focused).toEqual([])
    const restoring = setup()
    restoring.dismissable.close(true)
    expect(restoring.open.value).toBe(false)
    expect(restoring.focused).toEqual(['trigger'])
  })
})
