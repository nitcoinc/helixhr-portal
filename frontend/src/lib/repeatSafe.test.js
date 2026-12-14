import { describe, expect, it } from 'vitest'
import { repeatSafe } from './repeatSafe'

describe('repeatSafe', () => {
  it('passes a new message through untouched', () => {
    const speak = repeatSafe()
    expect(speak('Saved.')).toBe('Saved.')
    expect(speak('Reply sent')).toBe('Reply sent')
  })

  it('changes an identical repeat, and changes back on the next one', () => {
    const speak = repeatSafe()
    const first = speak('Saved.')
    const second = speak('Saved.')
    const third = speak('Saved.')
    expect(second).not.toBe(first)
    expect(second.trim()).toBe('Saved.')
    expect(third).not.toBe(second)
    expect(third).toBe(first)
  })

  it('keeps one memory per region', () => {
    const success = repeatSafe()
    const error = repeatSafe()
    success('Saved.')
    expect(error('Saved.')).toBe('Saved.')
  })
})
