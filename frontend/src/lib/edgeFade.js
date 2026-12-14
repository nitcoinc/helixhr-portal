// The fade on the edge of a horizontal scroller that has more beyond it, in
// place of a scrollbar the strips hide. Shared by TabBar and SegmentedChips.

/** Far enough in from the edge that a revealed item clears the fade. */
export const FADE_PX = 32

/** Which edges of a scroller have content beyond them. */
export function edgesOf(el) {
  return {
    left: el.scrollLeft > 1,
    right: el.scrollLeft + el.clientWidth < el.scrollWidth - 1,
  }
}

/** The `mask-image` that fades the edges that have more beyond them, or null
 * when neither does (an item at an unfaded edge is never dimmed). */
export function edgeMask(left, right) {
  if (!left && !right) return null
  const start = left ? 'transparent' : '#000'
  const end = right ? 'transparent' : '#000'
  return `linear-gradient(to right, ${start}, #000 ${FADE_PX}px, #000 calc(100% - ${FADE_PX}px), ${end})`
}
