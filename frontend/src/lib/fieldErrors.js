import { computed, nextTick, reactive, watch } from 'vue'

// Field-level errors for a form. `attrs(field)` (or `aria(field)`) goes on the
// control with `v-bind`; the message sits under it as
// `<p :id="errorId(field)">`. The control is `aria-invalid` and
// `aria-describedby` the message until the value changes or the next submit
// re-checks it. Submit stays enabled: the form validates, shows what is wrong
// and `focusFirst` moves to the first invalid control, so the reason is never
// behind a disabled button.
//
// `prefix` keeps ids unique per form. A group of controls (radio chips) takes
// the attrs on its container with `tabindex="-1"` so it can receive focus.
export function useFieldErrors(prefix) {
  const errors = reactive({})
  const count = computed(() => Object.values(errors).filter(Boolean).length)

  // One line above the form, only when more than one field is wrong; a single
  // error is already beside its field and holds the focus.
  const summary = computed(() => (count.value > 1 ? `${count.value} fields need an answer. They are marked below.` : ''))

  const errorId = (field) => `${prefix}-${field}-error`

  function aria(field) {
    return {
      'aria-invalid': errors[field] ? 'true' : 'false',
      'aria-describedby': errors[field] ? errorId(field) : undefined,
    }
  }

  // frappe-ui's FormControl owns its input's id (its label points at it), so
  // it takes `aria(field)` alone; a native control takes `attrs(field)`.
  function attrs(field) {
    return { id: `${prefix}-${field}`, ...aria(field) }
  }

  function set(field, message) {
    errors[field] = message
  }

  function clear(field) {
    delete errors[field]
  }

  function reset() {
    for (const field of Object.keys(errors)) delete errors[field]
  }

  /** True when `value` is filled in; otherwise sets `message` and returns false. */
  function ensure(field, value, message) {
    const filled = typeof value === 'string' ? value.trim() !== '' : Boolean(value)
    if (filled) clear(field)
    else set(field, message)
    return filled
  }

  /** Clear `field` when `source` (a getter or ref) changes: the person is fixing it. */
  function clearOnChange(field, source) {
    watch(source, () => clear(field))
  }

  /** Focus the first invalid control under `root` (default: the page). */
  async function focusFirst(root) {
    await nextTick()
    const scope = root?.value ?? root ?? document
    scope.querySelector('[aria-invalid="true"]')?.focus()
  }

  return { errors, count, summary, errorId, aria, attrs, set, clear, reset, ensure, clearOnChange, focusFirst }
}
