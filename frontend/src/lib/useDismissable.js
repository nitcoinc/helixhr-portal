import { onClickOutside, useEventListener } from '@vueuse/core'

// One dismissal behaviour for the hand-rolled popovers (saved views, columns,
// keyboard shortcuts, my exports). Native `popover="auto"` would give this for
// free; until it is Widely available this is the same three rules:
//   - a click outside the panel closes it (a click on the trigger is the
//     trigger's own toggle, so it is ignored here);
//   - Escape closes it, and when focus was inside, focus goes back to the
//     trigger rather than falling to <body> as the panel hides;
//   - focus moving to anything outside the trigger and panel closes it, so
//     Tab never leaves an open panel behind.

const elementOf = (target) => target?.$el ?? target ?? null

/** The behaviour with no component around it. `open` is a ref; `trigger` and
 * `panel` are refs to elements (or component instances). Returns the two
 * document handlers and `close(restoreFocus)`. */
export function createDismissable(open, { trigger, panel }) {
  const inside = (node) => {
    if (!node) return false
    return [elementOf(trigger.value), elementOf(panel.value)].some((el) => !!el?.contains?.(node))
  }

  function close(restoreFocus = false) {
    // Focus first: a panel that unmounts (v-if) takes its focused child with it.
    if (restoreFocus) elementOf(trigger.value)?.focus?.()
    open.value = false
  }

  function onKeydown(event) {
    if (!open.value || event.key !== 'Escape') return
    // An Escape from elsewhere (a dialog above) is not ours. Safari leaves
    // focus on <body> after a click on a button, so that counts as inside.
    if (!inside(event.target) && event.target?.tagName !== 'BODY') return
    close(true)
  }

  function onFocusin(event) {
    if (open.value && !inside(event.target)) close()
  }

  return { close, onKeydown, onFocusin }
}

/** Wires `createDismissable` to the document for a component's lifetime. */
export function useDismissable(open, { trigger, panel }) {
  const dismissable = createDismissable(open, { trigger, panel })
  onClickOutside(panel, () => dismissable.close(), { ignore: [trigger] })
  useEventListener(document, 'keydown', dismissable.onKeydown)
  useEventListener(document, 'focusin', dismissable.onFocusin)
  return { close: dismissable.close }
}
