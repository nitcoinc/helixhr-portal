import { afterEach, describe, expect, it, vi } from 'vitest'
import { effectScope } from 'vue'
import { useIsDesktop } from './useIsDesktop'

function mockMatchMedia(matches) {
  const listeners = new Set()
  const query = {
    matches,
    addEventListener: vi.fn((_type, listener) => listeners.add(listener)),
    removeEventListener: vi.fn((_type, listener) => listeners.delete(listener)),
  }
  vi.stubGlobal('window', { matchMedia: vi.fn(() => query) })
  return { query, change: (next) => listeners.forEach((listener) => listener({ matches: next })) }
}

afterEach(() => vi.unstubAllGlobals())

describe('useIsDesktop', () => {
  it('is already true on the first read at desktop width', () => {
    mockMatchMedia(true)
    const scope = effectScope()
    expect(scope.run(() => useIsDesktop()).value).toBe(true)
    scope.stop()
  })

  it('is false on the first read at phone width', () => {
    mockMatchMedia(false)
    const scope = effectScope()
    expect(scope.run(() => useIsDesktop()).value).toBe(false)
    scope.stop()
  })

  it('follows the viewport and lets go of the listener with its scope', () => {
    const media = mockMatchMedia(false)
    const scope = effectScope()
    const isDesktop = scope.run(() => useIsDesktop())
    media.change(true)
    expect(isDesktop.value).toBe(true)
    scope.stop()
    expect(media.query.removeEventListener).toHaveBeenCalledWith('change', expect.any(Function))
  })
})
