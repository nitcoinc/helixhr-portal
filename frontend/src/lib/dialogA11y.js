// P2-U9, accessibility: frappe-ui's `Dialog` renders its close control as
// `<Button variant="ghost">` containing only an `<svg>`, so the button has
// no accessible name. A screen-reader user hears "button" and a keyboard
// user tabbing the dialog hits an unlabelled control; the e2e suite had to
// address it by position, which is the tell.
//
// It is fixed here rather than in the component because the alternative --
// overriding Dialog's `body-header` slot -- also removes reka-ui's
// `DialogTitle`, and the dialog's own `aria-labelledby` points at the id
// that component registers. Trading a labelled close button for an unnamed
// dialog is not a fix. Editing `node_modules/frappe-ui` is not an option.
//
// So: one observer, installed once by the app shell, that names the control
// after reka-ui teleports the dialog into `document.body`. `frontend/tests/
// e2e/hardening.spec.ts` asserts every dialog's close button has a name, so
// if a frappe-ui upgrade moves this markup the suite says so instead of the
// label quietly disappearing.
//
// The same observer lets the system Back gesture close a dialog. reka-ui
// dialogs are `div[role=dialog]`, not native `<dialog>`, so the browser knows
// nothing of them and Back pops the router under an open sheet. Where
// `CloseWatcher` exists (Chromium, so Android Chrome) each open dialog gets
// one, and its close request becomes an Escape keydown on the dialog: reka-ui
// dismisses its top layer on Escape, so Back runs through whatever the sheet
// does with Escape, a "keep editing" guard included. Elsewhere Back behaves as
// it always did.

const LABEL = 'Close'

/**
 * The close control of one open dialog, or null.
 *
 * Found structurally, not by class name: `DialogTitle as="header"` renders
 * the `<header>`, its grandparent is the header row, and the row's only
 * direct-child button is the close control. Every other button in a dialog
 * belongs to this app's own content and is already labelled.
 */
function closeButton(dialog) {
  const header = dialog.querySelector('header')
  const row = header?.parentElement?.parentElement
  return row?.querySelector(':scope > button') || null
}

/** Dialogs with a live CloseWatcher. A watcher is single-use. */
const watchers = new Map()
// A real Escape reaches reka-ui as a keydown, and Chrome then also fires the
// open watcher as that key's default action. Calling `preventDefault()` on the
// key would stop the second close but also stop reka-ui, which skips a
// default-prevented Escape, so the key is only noted for the rest of its task
// and the watcher's close is ignored instead.
let realEscape = false

function onRealEscape(event) {
  if (event.key !== 'Escape' || !event.isTrusted || !watchers.size) return
  realEscape = true
  setTimeout(() => {
    realEscape = false
  }, 0)
}

function isOpen(dialog) {
  return dialog.isConnected && dialog.getAttribute('data-state') !== 'closed'
}

function closeOnBack(dialog) {
  if (typeof globalThis.CloseWatcher !== 'function' || watchers.has(dialog) || !isOpen(dialog)) return
  let watcher
  try {
    watcher = new globalThis.CloseWatcher()
  } catch {
    return
  }
  watchers.set(dialog, watcher)
  watcher.onclose = () => {
    if (watchers.get(dialog) !== watcher) return
    watchers.delete(dialog)
    if (!realEscape) {
      dialog.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
    }
    // Still open after the Escape: the dialog kept itself open (unsaved
    // input), so the next Back needs a watcher too. A dialog that is in fact
    // closing is swept by the observer below once it leaves.
    closeOnBack(dialog)
  }
}

function releaseWatchers() {
  for (const [dialog, watcher] of watchers) {
    if (isOpen(dialog)) continue
    watcher.destroy()
    watchers.delete(dialog)
  }
}

function labelDialogsIn(root) {
  const dialogs =
    root instanceof Element
      ? [...(root.matches('[role="dialog"]') ? [root] : []), ...root.querySelectorAll('[role="dialog"]')]
      : []
  for (const dialog of dialogs) {
    const button = closeButton(dialog)
    if (button && !button.getAttribute('aria-label') && !button.textContent.trim()) {
      button.setAttribute('aria-label', LABEL)
    }
    closeOnBack(dialog)
  }
}

let observer = null

/** Start naming dialog close buttons and bridging the system Back gesture to Escape. Idempotent. */
export function watchDialogs() {
  if (observer || typeof document === 'undefined') return
  labelDialogsIn(document.body)
  window.addEventListener('keydown', onRealEscape, true)
  observer = new MutationObserver((records) => {
    for (const record of records) {
      for (const node of record.addedNodes) labelDialogsIn(node)
    }
    releaseWatchers()
  })
  // `subtree`, because where reka-ui's `DialogPortal` mounts is its
  // decision, not ours -- `body` today, the shell's `#modals` container if
  // that ever changes. The callback does nothing unless an added node
  // contains a `[role="dialog"]`, so the cost is one `querySelectorAll` on
  // nodes that are being inserted anyway.
  // `data-state` catches a dialog that is closing but still in the DOM for
  // its exit animation.
  observer.observe(document.body, {
    childList: true,
    subtree: true,
    attributes: true,
    attributeFilter: ['data-state'],
  })
}

export function unwatchDialogs() {
  observer?.disconnect()
  observer = null
  for (const watcher of watchers.values()) watcher.destroy()
  watchers.clear()
  realEscape = false
  window.removeEventListener('keydown', onRealEscape, true)
}
