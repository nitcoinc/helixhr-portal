import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// The vitest environment has no DOM, so the few browser objects the module
// touches are small fakes. What matters here is the CloseWatcher bridge: one
// watcher per open dialog, Back turned into an Escape keydown on the dialog,
// a fresh watcher when the dialog stays open, and no second close for a real
// Escape key.

class FakeElement {
  constructor() {
    this.isConnected = true
    this.attrs = {}
    this.events = []
  }
  matches(selector) {
    return selector === '[role="dialog"]'
  }
  querySelectorAll() {
    return []
  }
  querySelector() {
    return null
  }
  getAttribute(name) {
    return this.attrs[name] ?? null
  }
  setAttribute(name, value) {
    this.attrs[name] = value
  }
  dispatchEvent(event) {
    this.events.push(event)
  }
}

class FakeKeyboardEvent {
  constructor(type, init) {
    this.type = type
    Object.assign(this, init)
  }
}

class FakeCloseWatcher {
  static instances = []
  constructor() {
    this.destroyed = false
    FakeCloseWatcher.instances.push(this)
  }
  destroy() {
    this.destroyed = true
  }
  /** What the browser does for the Back gesture. */
  close() {
    this.destroyed = true
    this.onclose?.()
  }
}

let observerCallback
let keydownListeners
let dialogA11y

const live = () => FakeCloseWatcher.instances.filter((watcher) => !watcher.destroyed)

/** The page inserts a dialog; the observer reports it. */
function open() {
  const dialog = new FakeElement()
  observerCallback([{ addedNodes: [dialog] }])
  return dialog
}

/** The dialog leaves the DOM, or starts its exit animation. */
function close(dialog, how = 'removed') {
  if (how === 'removed') dialog.isConnected = false
  else dialog.setAttribute('data-state', 'closed')
  observerCallback([{ addedNodes: [] }])
}

beforeEach(async () => {
  vi.resetModules()
  vi.useFakeTimers()
  FakeCloseWatcher.instances = []
  keydownListeners = new Map()
  vi.stubGlobal('Element', FakeElement)
  vi.stubGlobal('KeyboardEvent', FakeKeyboardEvent)
  vi.stubGlobal('CloseWatcher', FakeCloseWatcher)
  vi.stubGlobal('MutationObserver', class {
    constructor(callback) {
      observerCallback = callback
    }
    observe() {}
    disconnect() {}
  })
  vi.stubGlobal('window', {
    addEventListener: (type, listener) => keydownListeners.set(type, listener),
    removeEventListener: (type) => keydownListeners.delete(type),
  })
  const body = new FakeElement()
  body.matches = () => false
  vi.stubGlobal('document', { body })
  dialogA11y = await import('./dialogA11y')
  dialogA11y.watchDialogs()
})

afterEach(() => {
  dialogA11y.unwatchDialogs()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('closing a dialog with the Back gesture', () => {
  it('creates one watcher per opened dialog and destroys it when the dialog leaves', () => {
    const first = open()
    const second = open()
    expect(live()).toHaveLength(2)

    close(first)
    expect(live()).toHaveLength(1)
    close(second, 'closing')
    expect(live()).toHaveLength(0)
  })

  it('does not create a second watcher for a dialog it already tracks', () => {
    const dialog = open()
    observerCallback([{ addedNodes: [dialog] }])
    expect(FakeCloseWatcher.instances).toHaveLength(1)
  })

  it('turns the close request into an Escape keydown on the dialog', () => {
    const dialog = open()
    live()[0].close()
    expect(dialog.events).toHaveLength(1)
    expect(dialog.events[0]).toMatchObject({ type: 'keydown', key: 'Escape', bubbles: true })
  })

  it('gives a dialog that is still open after Escape a fresh watcher', () => {
    const dialog = open()
    const [spent] = live()
    spent.close()
    expect(live()).toHaveLength(1)
    expect(live()[0]).not.toBe(spent)

    // The fresh one works the same way, and a dialog that does close takes
    // its watcher with it.
    live()[0].close()
    expect(dialog.events).toHaveLength(2)
    close(dialog)
    expect(live()).toHaveLength(0)
  })

  it('does not re-arm a dialog that has already closed', () => {
    const dialog = open()
    const [watcher] = live()
    dialog.setAttribute('data-state', 'closed')
    watcher.close()
    expect(live()).toHaveLength(0)
  })

  it('does not close twice for a real Escape key', () => {
    const dialog = open()
    keydownListeners.get('keydown')({ key: 'Escape', isTrusted: true })
    // Chrome fires the watcher as the key's default action, in the same task.
    live()[0].close()
    expect(dialog.events).toHaveLength(0)
    expect(live()).toHaveLength(1)

    // The next Back is not a key press.
    vi.runAllTimers()
    live()[0].close()
    expect(dialog.events).toHaveLength(1)
  })

  it('ignores an Escape that a script dispatched', () => {
    const dialog = open()
    keydownListeners.get('keydown')({ key: 'Escape', isTrusted: false })
    live()[0].close()
    expect(dialog.events).toHaveLength(1)
  })

  it('destroys every watcher when the observer is stopped', () => {
    open()
    open()
    dialogA11y.unwatchDialogs()
    expect(live()).toHaveLength(0)
    expect(keydownListeners.has('keydown')).toBe(false)
  })
})

describe('a browser without CloseWatcher', () => {
  it('creates no watcher and never throws', () => {
    vi.stubGlobal('CloseWatcher', undefined)
    expect(() => open()).not.toThrow()
    expect(FakeCloseWatcher.instances).toHaveLength(0)
  })
})
