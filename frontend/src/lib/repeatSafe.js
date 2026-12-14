const NO_BREAK_SPACE = ' '

/**
 * A screen reader may skip a message identical to the previous one from the
 * same live region, even when the region was emptied in between. The function
 * this returns passes text through, but adds a no-break space to a message
 * that repeats the last one it returned, so the region's text really changes.
 * Make one per live region.
 */
export function repeatSafe() {
  let last = ''
  return (text) => {
    const line = text === last ? `${text}${NO_BREAK_SPACE}` : text
    last = line
    return line
  }
}
