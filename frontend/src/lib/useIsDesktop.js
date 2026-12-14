import { onScopeDispose, ref } from 'vue'

// One breakpoint decides the *shape*, never the identity: the URL is the same
// at both widths (KTD5). 1024px is where the shell drops the phone tab bar for
// the side nav, so it is also where there is room for a list and a record side
// by side.
//
// Leave, Approvals and Requests each carried a byte-identical copy of this,
// literal included. It is behaviour, not presentation, so it lives here rather
// than becoming a shared UI primitive (P2-R9).
const DESKTOP = '(min-width: 1024px)'

/** `true` while the viewport is at desktop width. Read when the page is set
 * up, so a desktop first render is the desktop shape: starting at the phone
 * shape would build one layout, throw it away and build the other before the
 * first paint. */
export function useIsDesktop() {
  const query = window.matchMedia(DESKTOP)
  const isDesktop = ref(query.matches)
  function sync(event) {
    isDesktop.value = event.matches
  }
  query.addEventListener('change', sync)
  onScopeDispose(() => query.removeEventListener('change', sync))
  return isDesktop
}
