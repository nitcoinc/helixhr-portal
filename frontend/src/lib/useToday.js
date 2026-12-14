import { getCurrentScope, onScopeDispose, ref } from 'vue'
import { today } from './dates'

/**
 * The user's today as a ref that moves on when the day does. An installed
 * app is backgrounded and resumed rather than reloaded, so the date a page
 * read at setup is yesterday's the next morning. Like the unread count
 * (unread.js) it is read again when the page becomes visible, and not on a
 * timer: a hidden page needs no clock.
 */
export function createToday(target = document) {
  const day = ref(today())
  const refresh = () => {
    if (target.visibilityState !== 'hidden') day.value = today()
  }
  target.addEventListener('visibilitychange', refresh)
  // An installed app resumed on iOS may deliver only `focus`.
  window.addEventListener('focus', refresh)
  const stop = () => {
    target.removeEventListener('visibilitychange', refresh)
    window.removeEventListener('focus', refresh)
  }
  return { day, stop }
}

/** `createToday`, stopped when the calling component unmounts. */
export function useToday() {
  const { day, stop } = createToday()
  if (getCurrentScope()) onScopeDispose(stop)
  return day
}
