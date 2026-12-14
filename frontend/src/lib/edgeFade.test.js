import { describe, expect, it } from 'vitest'
import { FADE_PX, edgeMask, edgesOf } from './edgeFade'

describe('edge fade', () => {
  it('finds the edges that have more beyond them', () => {
    expect(edgesOf({ scrollLeft: 0, clientWidth: 300, scrollWidth: 600 })).toEqual({ left: false, right: true })
    expect(edgesOf({ scrollLeft: 100, clientWidth: 300, scrollWidth: 600 })).toEqual({ left: true, right: true })
    expect(edgesOf({ scrollLeft: 300, clientWidth: 300, scrollWidth: 600 })).toEqual({ left: true, right: false })
  })

  it('has nothing to fade when everything fits', () => {
    expect(edgesOf({ scrollLeft: 0, clientWidth: 300, scrollWidth: 300 })).toEqual({ left: false, right: false })
    expect(edgeMask(false, false)).toBeNull()
  })

  it('fades only the edges with more beyond them', () => {
    expect(edgeMask(false, true)).toBe(`linear-gradient(to right, #000, #000 ${FADE_PX}px, #000 calc(100% - ${FADE_PX}px), transparent)`)
    expect(edgeMask(true, false)).toContain('to right, transparent, #000')
  })
})
