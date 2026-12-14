import { describe, expect, it } from 'vitest'
import { ariaSortValue, sortArrow, sortMessage } from './sortAria'

describe('sort aria', () => {
  it('sets aria-sort on the sorted column only', () => {
    expect(ariaSortValue(true, 'asc')).toBe('ascending')
    expect(ariaSortValue(true, 'desc')).toBe('descending')
    expect(ariaSortValue(false, 'asc')).toBeUndefined()
  })

  it('shows a neutral glyph on a column that is not sorted', () => {
    expect(sortArrow('ascending')).toBe('↑')
    expect(sortArrow('descending')).toBe('↓')
    expect(sortArrow(undefined)).toBe('↕')
  })

  it('announces the column and direction, or that the sort was cleared', () => {
    expect(sortMessage('Name', 'asc')).toBe('Sorted by Name, ascending')
    expect(sortMessage('Leaves', 'desc')).toBe('Sorted by Leaves, descending')
    expect(sortMessage('Name', null)).toBe('Sort cleared')
  })
})
