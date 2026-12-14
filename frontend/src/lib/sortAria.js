// The accessible side of a sortable table header, shared by the three tables
// that sort: `aria-sort` goes on the sorted column only (never "none"), the
// unsorted ones show a neutral glyph so they read as sortable, and each sort
// is announced once, through a status element that is already in the DOM.

/** `aria-sort` for a header: undefined unless this is the sorted column.
 * `order` is 'asc' or 'desc'. */
export function ariaSortValue(isSorted, order) {
  if (!isSorted) return undefined
  return order === 'desc' ? 'descending' : 'ascending'
}

/** The decorative glyph beside a header's label. */
export function sortArrow(ariaSort) {
  return { ascending: '↑', descending: '↓' }[ariaSort] ?? '↕'
}

/** What a screen reader hears after a sort. A null `order` is a cleared sort. */
export function sortMessage(label, order) {
  if (!order) return 'Sort cleared'
  return `Sorted by ${label}, ${order === 'desc' ? 'descending' : 'ascending'}`
}
