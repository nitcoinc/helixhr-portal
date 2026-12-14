/**
 * One fetch in flight, however often a page asks.
 *
 * frappe-ui keeps whichever response lands last, so two overlapping fetches
 * of the same resource can leave the screen on the older question. This
 * wraps a fetch so a request made while one is running is not sent; the
 * fetch is run once more when the first finishes, and `run` reads the page's
 * params at that moment, so the last question asked is the last one answered.
 *
 * A failed run is swallowed here: the resource carries the error for
 * AsyncState to show, and the next call starts afresh.
 */
export function serialReload(run) {
  let inflight = null
  let again = false

  function reload() {
    if (inflight) {
      again = true
      return inflight
    }
    // Started synchronously, so the resource is loading on the first render.
    inflight = new Promise((resolve) => resolve(run()))
      .catch(() => {})
      .then(() => {
        inflight = null
        if (!again) return undefined
        again = false
        return reload()
      })
    return inflight
  }
  return reload
}
