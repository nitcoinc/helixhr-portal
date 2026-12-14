<script setup>
// Plan 2026-10-17-001 U3 (R17). The one search input. Every search on the
// portal already shows its label ("Search", "Find a report", "Find a
// person"), so this one does too -- a placeholder is a hint, never the
// name. 44px at every pointer, like the native inputs Reports and People &
// access use. Attributes (`maxlength`, `data-testid`, `autocomplete`) land
// on the input; lay it out with a wrapper.
//
// The field keeps what is typed in its own state, so a page that only
// listens (`@update:model-value`) and never reads the text in its template
// does not re-render on every keystroke. A page that does bind `v-model`
// behaves as before; `modelValue` still sets the text from outside.
import { ref, useId, watch } from 'vue'

defineOptions({ inheritAttrs: false })
const props = defineProps({
  modelValue: { type: String, default: '' },
  label: { type: String, default: 'Search' },
  placeholder: { type: String, default: '' },
})
const emit = defineEmits(['update:modelValue'])
const id = useId()
const text = ref(props.modelValue)
watch(
  () => props.modelValue,
  (value) => {
    text.value = value
  },
)

function onInput(event) {
  text.value = event.target.value
  emit('update:modelValue', text.value)
}

/** Sets the text from the page and tells it, for a page that does not bind
 * the value: the same call whether or not the text already matched. */
function setText(value) {
  text.value = value
  emit('update:modelValue', value)
}
defineExpose({ setText })
</script>

<template>
  <div>
    <label
      :for="id"
      class="mb-1 block text-sm text-ink-gray-7"
    >{{ label }}</label>
    <input
      :id="id"
      autocorrect="off"
      autocapitalize="none"
      spellcheck="false"
      enterkeyhint="search"
      v-bind="$attrs"
      :value="text"
      type="search"
      :placeholder="placeholder"
      class="min-h-11 w-full rounded-md border border-outline-gray-2 bg-surface-white px-2.5 py-1.5 text-sm text-ink-gray-8"
      @input="onInput"
    >
  </div>
</template>
