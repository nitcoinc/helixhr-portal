<script setup>
import { computed, nextTick, ref, useId, watch } from 'vue'
import { call } from '@/lib/api'
import { isSubmitEnter } from '@/lib/keys'
import { useDebouncedSearch } from '@/lib/useDebouncedSearch'

// Plan 2026-10-04-001 U3 (resolved decision 14): one scoped, single-select
// typeahead for every entity filter. Options come only from
// `search_report_options`, which resolves access for THIS report first, so
// the picker can never offer a value the report would refuse. ARIA 1.2
// combobox: the input owns a listbox popup; arrow keys move
// `aria-activedescendant`, Enter picks, Escape closes.
// Plan 2026-10-05-001 U7 (KTD7): focus browses -- an empty query lists the
// active in-scope options; typing searches every status.
const props = defineProps({
  reportKey: { type: String, required: true },
  /** The catalog filter spec: `{name, type, label}`. */
  filter: { type: Object, required: true },
  modelValue: { type: String, default: '' },
  /** A dependent picker's parent values, e.g. `{ project }` for tasks. */
  context: { type: Object, default: null },
})
const emit = defineEmits(['update:modelValue'])

const id = useId()
const listId = `${id}-list`
const text = ref('')
const selectedLabel = ref('')
const open = ref(false)
const active = ref(-1)

async function fetchOptions(params) {
  return call('helixhr.api.search_report_options', {
    report_key: props.reportKey,
    filter: props.filter.name,
    context: props.context ? JSON.stringify(props.context) : undefined,
    ...params,
  })
}

// A value that arrived from the URL (or a saved view) shows its label, not
// its id. Out of scope resolves to nothing; the id stays visible and the
// server reports it in `filters_removed`.
watch(
  () => props.modelValue,
  async (value) => {
    if (!value) {
      selectedLabel.value = ''
      text.value = ''
      return
    }
    if (selectedLabel.value && text.value === selectedLabel.value) return
    text.value = value
    try {
      const [option] = await fetchOptions({ value })
      if (option && props.modelValue === value) {
        selectedLabel.value = option.label
        text.value = option.label
      }
    } catch {
      // The id is still shown; the report itself will say if it is refused.
    }
  },
  { immediate: true },
)

// The text in the box is a search only when it is not the chosen label.
const needle = () => (text.value === selectedLabel.value ? '' : text.value.trim())

// Latest-wins: an older answer never replaces a newer one. The needle is
// read when the lookup runs, as it always was.
const {
  search,
  results: options,
  loading,
  error,
} = useDebouncedSearch(async () => (await fetchOptions({ query: needle() })) || [], { initial: [] })
const failed = computed(() => !!error.value)
// Only real options go in the listbox; loading, failure and "no matches" are
// the status line's.
const listed = computed(() => (loading.value || failed.value ? [] : options.value))
const statusText = computed(() => {
  if (!open.value) return ''
  if (loading.value) return 'Loading…'
  if (failed.value) return "Search didn't load. Keep typing to try again."
  if (!options.value.length) return 'No matches'
  return needle() ? '' : 'Showing active only — type to search completed'
})
// A failed search offers nothing to arrow onto, not the last answer.
watch(error, (value) => value && (options.value = []))

function onInput(event) {
  text.value = event.target.value
  open.value = true
  active.value = -1
  search()
}

function onFocus() {
  open.value = true
  active.value = -1
  search(undefined, 0)
}

function pick(option) {
  selectedLabel.value = option.label
  text.value = option.label
  open.value = false
  emit('update:modelValue', option.value)
}

function clear() {
  selectedLabel.value = ''
  text.value = ''
  options.value = []
  emit('update:modelValue', '')
}

// Browsers do not scroll to an `aria-activedescendant`, so the highlighted
// option is brought into the list's box by hand.
function revealActive() {
  nextTick(() => document.getElementById(`${listId}-${active.value}`)?.scrollIntoView({ block: 'nearest' }))
}

function onKeydown(event) {
  if (event.key === 'ArrowDown') {
    event.preventDefault()
    open.value = true
    if (options.value.length) {
      active.value = (active.value + 1) % options.value.length
      revealActive()
    }
  } else if (event.key === 'ArrowUp') {
    event.preventDefault()
    if (options.value.length) {
      active.value = (active.value - 1 + options.value.length) % options.value.length
      revealActive()
    }
  } else if (isSubmitEnter(event) && open.value && active.value >= 0) {
    event.preventDefault()
    pick(options.value[active.value])
  } else if (event.key === 'Escape') {
    open.value = false
  }
}

function onBlur() {
  // Let a mousedown on an option land first.
  setTimeout(() => {
    open.value = false
    text.value = props.modelValue ? selectedLabel.value || props.modelValue : ''
  }, 120)
}
</script>

<template>
  <div class="relative">
    <label
      :for="id"
      class="mb-1 block text-sm text-ink-gray-7"
    >{{ filter.label }}</label>
    <div class="flex items-center gap-1">
      <input
        :id="id"
        :value="text"
        type="text"
        role="combobox"
        autocomplete="off"
        aria-autocomplete="list"
        :aria-expanded="open ? 'true' : 'false'"
        :aria-controls="listId"
        :aria-activedescendant="open && active >= 0 ? `${listId}-${active}` : undefined"
        placeholder="Choose or type to search"
        class="min-h-11 w-full min-w-0 rounded-md border border-outline-gray-2 bg-surface-white px-2.5 py-1.5 text-sm text-ink-gray-8 sm:min-h-9"
        @input="onInput"
        @keydown="onKeydown"
        @focus="onFocus"
        @blur="onBlur"
      >
      <button
        v-if="modelValue"
        type="button"
        class="inline-flex size-11 shrink-0 cursor-pointer items-center justify-center rounded text-ink-gray-6 hover:bg-surface-gray-2 sm:size-9"
        :aria-label="`Clear ${filter.label}`"
        @click="clear"
      >
        &times;
      </button>
    </div>
    <!-- The status line stays mounted so a screen reader hears it change; the
         wrapper is only visually hidden while the picker is closed. -->
    <div :class="open ? 'surface-card elev-2 absolute z-20 mt-1 w-full min-w-[16rem]' : 'sr-only'">
      <ul
        v-show="open && listed.length"
        :id="listId"
        role="listbox"
        :aria-label="filter.label"
        class="max-h-72 overflow-y-auto p-1"
      >
        <li
          v-for="(option, index) in listed"
          :id="`${listId}-${index}`"
          :key="option.value"
          role="option"
          :aria-selected="option.value === modelValue ? 'true' : 'false'"
          class="cursor-pointer rounded px-3 py-2 text-sm"
          :class="index === active ? 'bg-surface-gray-2' : ''"
          @mousedown.prevent="pick(option)"
          @mouseenter="active = index"
        >
          <span class="block text-ink-gray-9">{{ option.label }}</span>
          <span class="block text-xs text-ink-gray-5">{{ option.value }}<template v-if="option.description"> · {{ option.description }}</template></span>
        </li>
      </ul>
      <p
        role="status"
        class="text-sm text-ink-gray-5"
        :class="statusText ? ['px-3 py-2', listed.length ? 'border-t border-outline-gray-1' : ''] : ''"
      >
        {{ statusText }}
      </p>
    </div>
  </div>
</template>
