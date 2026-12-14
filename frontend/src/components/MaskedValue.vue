<script setup>
import { computed } from 'vue'
import { spokenValue } from '@/lib/profileCorrection'

// A masked bank or ID value: the bullets stay on screen, and a screen reader
// hears "ending in 1234". `aria-label` on a plain <span> is ignored, so the
// spoken form is real text, hidden from sight.
const props = defineProps({
  /** The value exactly as the page prints it, e.g. "••••1234". */
  value: { type: String, default: '' },
})

const spoken = computed(() => spokenValue(props.value))
</script>

<template>
  <span v-if="spoken !== value"><span aria-hidden="true">{{ value }}</span><span class="sr-only">{{ spoken }}</span></span>
  <span v-else>{{ value }}</span>
</template>
