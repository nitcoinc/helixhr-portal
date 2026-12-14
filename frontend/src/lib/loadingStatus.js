import { onScopeDispose, ref, watch } from 'vue'
import { repeatSafe } from '@/lib/repeatSafe'

const DELAY_MS = 100

/**
 * The words for a `<p role="status">` that is in the page from the first
 * render. A live region that arrives already holding its text is often not
 * read, so the region stays mounted and empty and only its text changes:
 * `label` shows up a beat after `pending` turns true (a request that answers
 * at once says nothing) and goes again when it turns false. A second load
 * says the same words, so the repeat is made different for a screen reader.
 *
 * @param {import('vue').Ref<boolean>|(() => boolean)} pending
 * @param {() => string} label  evaluated when the words are due, not before
 * @returns {import('vue').Ref<string>}
 */
export function useLoadingStatus(pending, label, delay = DELAY_MS) {
  const status = ref('')
  const speak = repeatSafe()
  let timer = null
  watch(
    pending,
    (isPending) => {
      clearTimeout(timer)
      if (!isPending) {
        status.value = ''
        return
      }
      timer = setTimeout(() => {
        status.value = speak(label())
      }, delay)
    },
    { immediate: true },
  )
  onScopeDispose(() => clearTimeout(timer))
  return status
}
