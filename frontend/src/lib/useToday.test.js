import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { configureCalendar, formatLongDate, resetCalendar } from './dates'
import { createToday } from './useToday'

// The node test environment has no document or window; a bare event target
// is all the helper touches.
function fakeEnvironment() {
  const doc = Object.assign(new EventTarget(), { visibilityState: 'visible' })
  vi.stubGlobal('window', new EventTarget())
  return doc
}

describe('createToday', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    configureCalendar({ timeZone: 'Asia/Kolkata', locale: 'en-GB' })
  })
  afterEach(() => {
    resetCalendar()
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('moves to the next day when the page becomes visible after midnight in the user zone', () => {
    // 20:00 UTC is 01:30 the next day in Kolkata.
    vi.setSystemTime(new Date('2026-12-13T17:00:00Z'))
    const doc = fakeEnvironment()
    const { day, stop } = createToday(doc)
    expect(day.value).toBe('2026-12-13')
    expect(formatLongDate(day.value)).toMatch(/^Sunday,? 13 December$/)

    vi.setSystemTime(new Date('2026-12-13T20:00:00Z'))
    doc.dispatchEvent(new Event('visibilitychange'))
    expect(day.value).toBe('2026-12-14')
    expect(formatLongDate(day.value)).toMatch(/^Monday,? 14 December$/)
    stop()
  })

  it('does not read the clock while the page is hidden', () => {
    vi.setSystemTime(new Date('2026-12-13T17:00:00Z'))
    const doc = fakeEnvironment()
    const { day, stop } = createToday(doc)
    vi.setSystemTime(new Date('2026-12-13T20:00:00Z'))
    doc.visibilityState = 'hidden'
    doc.dispatchEvent(new Event('visibilitychange'))
    expect(day.value).toBe('2026-12-13')
    stop()
  })

  it('stops listening once stopped', () => {
    vi.setSystemTime(new Date('2026-12-13T17:00:00Z'))
    const doc = fakeEnvironment()
    const { day, stop } = createToday(doc)
    stop()
    vi.setSystemTime(new Date('2026-12-13T20:00:00Z'))
    doc.dispatchEvent(new Event('visibilitychange'))
    expect(day.value).toBe('2026-12-13')
  })
})
