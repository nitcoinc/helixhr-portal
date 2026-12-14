import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { effectScope, nextTick, ref } from 'vue'
import { useLoadingStatus } from './loadingStatus'

describe('useLoadingStatus', () => {
  let scope
  beforeEach(() => {
    vi.useFakeTimers()
    scope = effectScope()
  })
  afterEach(() => {
    scope.stop()
    vi.useRealTimers()
  })

  const setup = (initial = false) => {
    const pending = ref(initial)
    const status = scope.run(() => useLoadingStatus(pending, () => 'Loading things…'))
    return { pending, status }
  }

  it('is empty until something is pending', () => {
    expect(setup().status.value).toBe('')
  })

  it('speaks a beat after it goes pending and clears when it settles', async () => {
    const { pending, status } = setup()
    pending.value = true
    await nextTick()
    expect(status.value).toBe('')
    vi.advanceTimersByTime(100)
    expect(status.value).toBe('Loading things…')
    pending.value = false
    await nextTick()
    expect(status.value).toBe('')
  })

  it('says nothing when it settles inside the pause', async () => {
    const { pending, status } = setup(true)
    pending.value = false
    await nextTick()
    vi.advanceTimersByTime(500)
    expect(status.value).toBe('')
  })

  it('words a second load differently from the first', async () => {
    const { pending, status } = setup()
    const spoken = []
    for (let n = 0; n < 2; n++) {
      pending.value = true
      await nextTick()
      vi.advanceTimersByTime(100)
      spoken.push(status.value)
      pending.value = false
      await nextTick()
    }
    expect(spoken[0]).not.toBe(spoken[1])
    expect(spoken[1].trim()).toBe(spoken[0])
  })

  it('stops its timer when the scope ends', async () => {
    const { pending, status } = setup()
    pending.value = true
    await nextTick()
    scope.stop()
    vi.advanceTimersByTime(500)
    expect(status.value).toBe('')
  })
})
