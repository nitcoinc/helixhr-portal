<script setup>
import { nextTick, ref, watch } from 'vue'
import { Button } from 'frappe-ui'

// The action row of a form sheet. While `confirming`, the discard prompt takes
// the row's place in the same grid cell, so the sheet does not change height
// and the hidden buttons leave the tab order. Focus lands on Keep.
// Driven by `useSheetClose`.
const props = defineProps({ confirming: { type: Boolean, default: false } })
defineEmits(['keep', 'discard'])

const prompt = ref(null)
watch(
  () => props.confirming,
  async (on) => {
    if (!on) return
    await nextTick()
    // Keep is the prompt's first button; frappe-ui's Button exposes no focus().
    prompt.value?.querySelector('button')?.focus()
  },
)
</script>

<template>
  <div
    class="grid"
    data-testid="sheet-actions"
  >
    <div
      class="col-start-1 row-start-1 flex flex-wrap items-center gap-2"
      :class="{ invisible: confirming }"
    >
      <slot />
    </div>
    <div
      v-if="confirming"
      ref="prompt"
      class="col-start-1 row-start-1 flex flex-wrap items-center gap-2"
      role="group"
      aria-labelledby="sheet-discard-title"
      data-testid="sheet-discard-prompt"
    >
      <p
        id="sheet-discard-title"
        class="text-sm text-ink-gray-8"
      >
        Discard what you typed?
      </p>
      <Button
        variant="solid"
        theme="blue"
        type="button"
        @click="$emit('keep')"
      >
        Keep editing
      </Button>
      <Button
        variant="subtle"
        theme="red"
        type="button"
        @click="$emit('discard')"
      >
        Discard
      </Button>
    </div>
  </div>
</template>
