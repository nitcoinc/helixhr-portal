import { nextTick, onScopeDispose, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRouter } from 'vue-router'

// One close path for a form sheet. A tap outside never closes it (the Dialog
// gets `disable-outside-click-to-close`); Escape, the close button, Cancel and
// Back all arrive here. A clean sheet closes. A dirty one shows the inline
// "Discard what you typed?" prompt (`SheetActions`) and stays open until the
// person answers. While the prompt shows, another Escape or Back means Keep,
// never Discard.
//
// `open` is any writable ref. `dirty()` says whether closing would lose typed
// input; omit it for a sheet with nothing worth guarding.
//
// Back where `CloseWatcher` is missing (or spent) pops the router under the
// open sheet. The route-leave guard below turns that pop into a close request
// and cancels it; vue-router restores the URL for a cancelled Back. Only a
// history pop is cancelled -- a link inside the sheet still navigates.

const FIELD = 'input, textarea, select'

export function useSheetClose({ open, dirty = () => false }) {
  const router = useRouter()
  const confirming = ref(false)
  let lastField = null
  let settling = false

  // frappe-ui reports one Escape or one close click twice (reka's dismiss and
  // its own handler), so a second request before the next input event is the
  // same one. A timer alone is not enough: a second key press that is already
  // queued runs before a zero-delay timer, so each new key press or click
  // (seen first, in the capture phase) also ends the window.
  function settle() {
    settling = true
    setTimeout(() => {
      settling = false
    }, 0)
  }

  function restoreFocus() {
    const target = lastField?.isConnected ? lastField : document.querySelector(`[role="dialog"] :is(${FIELD})`)
    target?.focus()
  }

  function keep() {
    confirming.value = false
    nextTick(restoreFocus)
  }

  function discard() {
    confirming.value = false
    open.value = false
  }

  function requestClose() {
    if (!open.value || settling) return
    settle()
    if (confirming.value) return keep()
    if (dirty()) {
      confirming.value = true
      return
    }
    open.value = false
  }

  /** For `@update:model-value` on the Dialog. */
  function onUpdate(value) {
    if (value) open.value = true
    else requestClose()
  }

  watch(open, (isOpen) => {
    if (!isOpen) confirming.value = false
  })

  if (typeof window !== 'undefined') {
    const onFocusIn = (event) => {
      const target = event.target
      if (open.value && !confirming.value && target?.matches?.(FIELD) && target.closest('[role="dialog"]')) {
        lastField = target
      }
    }
    const onNewInput = () => {
      settling = false
    }
    document.addEventListener('focusin', onFocusIn)
    document.addEventListener('keydown', onNewInput, true)
    document.addEventListener('click', onNewInput, true)
    onScopeDispose(() => {
      document.removeEventListener('focusin', onFocusIn)
      document.removeEventListener('keydown', onNewInput, true)
      document.removeEventListener('click', onNewInput, true)
    })
  }

  // On a pop the history has already moved to the target when the guard runs;
  // on a push it still sits on the page being left.
  onBeforeRouteLeave((to) => {
    if (!open.value || router.options.history.location !== to.fullPath) return true
    requestClose()
    return false
  })

  return { confirming, requestClose, keep, discard, onUpdate }
}
