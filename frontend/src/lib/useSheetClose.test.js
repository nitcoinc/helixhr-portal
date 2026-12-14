import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { effectScope, nextTick, ref } from 'vue'

// The vitest environment has no DOM, so window and document are small fakes
// and vue-router's guard registration is captured instead of installed.
const guards = []
// `history.location` is where the history already is when a guard runs: the
// target on a Back, still the page being left on a link.
const history = { location: '/leave' }
vi.mock('vue-router', () => ({
  onBeforeRouteLeave: (guard) => guards.push(guard),
  useRouter: () => ({ options: { history } }),
}))

const { useSheetClose } = await import('./useSheetClose')

function fakeField(connected = true) {
  return {
    isConnected: connected,
    focus: vi.fn(),
    matches: () => true,
    closest: () => ({}),
  }
}

let listeners
let fallbackField

beforeEach(() => {
  vi.useFakeTimers()
  guards.length = 0
  history.location = '/leave'
  listeners = {}
  fallbackField = fakeField()
  vi.stubGlobal('window', {
    addEventListener: (type, fn) => (listeners[type] = fn),
    removeEventListener: (type) => delete listeners[type],
  })
  vi.stubGlobal('document', {
    addEventListener: (type, fn) => (listeners[type] = fn),
    removeEventListener: (type) => delete listeners[type],
    querySelector: () => fallbackField,
  })
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

/** A sheet inside its own scope, as a component's setup would be. */
function setup({ dirty = false } = {}) {
  const open = ref(true)
  const typed = ref(dirty)
  const scope = effectScope()
  const sheet = scope.run(() => useSheetClose({ open, dirty: () => typed.value }))
  const registered = guards.at(-1)
  /** Leaving `/leave` for `/home`: a Back pops, anything else pushes. */
  const guard = ({ pop = false } = {}) => {
    history.location = pop ? '/home' : '/leave'
    return registered({ fullPath: '/home' }, { fullPath: '/leave' })
  }
  return { open, typed, sheet, scope, guard }
}

// Each real request is one task; frappe-ui sends it twice inside that task.
const nextTask = () => vi.advanceTimersByTimeAsync(0)

describe('useSheetClose', () => {
  it('closes a clean sheet without a prompt', () => {
    const { open, sheet } = setup()
    sheet.requestClose()
    expect(open.value).toBe(false)
    expect(sheet.confirming.value).toBe(false)
  })

  it('asks before closing a dirty sheet and leaves it open', () => {
    const { open, sheet } = setup({ dirty: true })
    sheet.requestClose()
    expect(sheet.confirming.value).toBe(true)
    expect(open.value).toBe(true)
  })

  it('treats the doubled close request of one Escape as one', async () => {
    const { sheet } = setup({ dirty: true })
    sheet.onUpdate(false)
    sheet.onUpdate(false)
    expect(sheet.confirming.value).toBe(true)
    await nextTask()
    // The second, separate Escape is Keep, never Discard.
    sheet.onUpdate(false)
    expect(sheet.confirming.value).toBe(false)
  })

  it('counts a second Escape that arrives before the timer as a new one', () => {
    const { sheet } = setup({ dirty: true })
    sheet.onUpdate(false)
    expect(sheet.confirming.value).toBe(true)
    // The next key press is seen in the capture phase before the dialog handles it.
    listeners.keydown()
    sheet.onUpdate(false)
    expect(sheet.confirming.value).toBe(false)
  })

  it('does not re-prompt when the doubled request follows a Keep', async () => {
    const { sheet } = setup({ dirty: true })
    sheet.requestClose()
    await nextTask()
    sheet.onUpdate(false)
    sheet.onUpdate(false)
    expect(sheet.confirming.value).toBe(false)
  })

  it('Discard closes; Keep returns focus to the last field typed in', async () => {
    const { open, sheet } = setup({ dirty: true })
    const field = fakeField()
    listeners.focusin({ target: field })
    sheet.requestClose()
    sheet.keep()
    await nextTick()
    expect(field.focus).toHaveBeenCalled()
    expect(open.value).toBe(true)

    await nextTask()
    sheet.requestClose()
    sheet.discard()
    expect(open.value).toBe(false)
    expect(sheet.confirming.value).toBe(false)
  })

  it('falls back to the first field when the last one is gone', async () => {
    const { sheet } = setup({ dirty: true })
    listeners.focusin({ target: fakeField(false) })
    sheet.requestClose()
    sheet.keep()
    await nextTick()
    expect(fallbackField.focus).toHaveBeenCalled()
  })

  it('clears the prompt when the sheet is closed from outside', async () => {
    const { open, sheet } = setup({ dirty: true })
    sheet.requestClose()
    open.value = false
    await nextTick()
    expect(sheet.confirming.value).toBe(false)
  })

  describe('route-leave guard', () => {
    it('lets a link navigate while the sheet is open', () => {
      const { guard, open } = setup({ dirty: true })
      expect(guard()).toBe(true)
      expect(open.value).toBe(true)
    })

    it('turns Back into a close request and cancels the navigation', () => {
      const { guard, open, sheet } = setup({ dirty: true })
      expect(guard({ pop: true })).toBe(false)
      expect(sheet.confirming.value).toBe(true)
      expect(open.value).toBe(true)
    })

    it('closes a clean sheet on Back, again cancelling the navigation', () => {
      const { guard, open } = setup()
      expect(guard({ pop: true })).toBe(false)
      expect(open.value).toBe(false)
    })

    it('treats Back while the prompt shows as Keep, every time', async () => {
      const { guard, open, sheet } = setup({ dirty: true })
      guard({ pop: true })
      await nextTask()
      expect(guard({ pop: true })).toBe(false)
      expect(sheet.confirming.value).toBe(false)
      expect(open.value).toBe(true)
      await nextTask()
      expect(guard({ pop: true })).toBe(false)
      expect(sheet.confirming.value).toBe(true)
    })

    it('lets a Back through once the sheet is closed', () => {
      const { guard, open } = setup()
      open.value = false
      expect(guard({ pop: true })).toBe(true)
    })
  })

  it('removes its listeners with the scope', () => {
    const { scope } = setup()
    scope.stop()
    expect(listeners.focusin).toBeUndefined()
    expect(listeners.keydown).toBeUndefined()
    expect(listeners.click).toBeUndefined()
  })
})
