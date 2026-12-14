<script setup>
import { reactive, ref } from 'vue'
import { createResource, FormControl, Button } from 'frappe-ui'
import { useFieldErrors } from '@/lib/fieldErrors'
import { toPlainError } from '@/lib/errorMap'

// P5-KTD12: name, start time, end time, and the check-in/check-out window
// (both stored as minutes on Shift Type -- HRMS's own field shape).
const props = defineProps({
  shiftTypes: { type: Array, required: true },
})
const emit = defineEmits(['saved'])

const editing = ref(null)
const form = reactive({
  name: '',
  start_time: '',
  end_time: '',
  begin_check_in_before_shift_start_time: 0,
  allow_check_out_after_shift_end_time: 0,
})
const formError = ref('')
const formEl = ref(null)
const { count, summary, errors, errorId, aria, ensure, reset: resetErrors, clearOnChange, focusFirst } =
  useFieldErrors('shift-type')
clearOnChange('name', () => form.name)
clearOnChange('start_time', () => form.start_time)
clearOnChange('end_time', () => form.end_time)

function startCreate() {
  editing.value = '__new__'
  Object.assign(form, {
    name: '',
    start_time: '',
    end_time: '',
    begin_check_in_before_shift_start_time: 0,
    allow_check_out_after_shift_end_time: 0,
  })
  formError.value = ''
  resetErrors()
}

function startEdit(row) {
  editing.value = row.name
  Object.assign(form, {
    name: row.name,
    start_time: row.start_time || '',
    end_time: row.end_time || '',
    begin_check_in_before_shift_start_time: row.begin_check_in_before_shift_start_time || 0,
    allow_check_out_after_shift_end_time: row.allow_check_out_after_shift_end_time || 0,
  })
  formError.value = ''
  resetErrors()
}

function cancel() {
  editing.value = null
  formError.value = ''
}

const save = createResource({ url: 'helixhr.api.save_shift_type', method: 'POST' })

async function submit() {
  if (save.loading) return
  formError.value = ''
  const isNew = editing.value === '__new__'
  resetErrors()
  if (isNew) ensure('name', form.name, 'Give the shift a name.')
  ensure('start_time', form.start_time, 'Choose the start time.')
  ensure('end_time', form.end_time, 'Choose the end time.')
  if (count.value) {
    await focusFirst(formEl)
    return
  }
  try {
    await save.submit({
      name: isNew ? form.name : editing.value,
      start_time: form.start_time,
      end_time: form.end_time,
      begin_check_in_before_shift_start_time: form.begin_check_in_before_shift_start_time,
      allow_check_out_after_shift_end_time: form.allow_check_out_after_shift_end_time,
    })
    editing.value = null
    emit('saved')
  } catch (error) {
    formError.value = toPlainError(error, 'Could not save that. Please try again.')
  }
}
</script>

<template>
  <div class="space-y-4">
    <div class="flex items-center justify-between">
      <h2 class="label">
        Shift types
      </h2>
      <Button
        variant="outline"
        @click="startCreate"
      >
        New shift type
      </Button>
    </div>

    <div class="surface-card elev-1 divide-y divide-outline-gray-1">
      <div
        v-for="row in props.shiftTypes"
        :key="row.name"
        class="flex items-center justify-between gap-3 px-4 py-3"
        data-testid="settings-shift-type-row"
      >
        <div class="min-w-0">
          <p class="truncate font-medium text-ink-gray-9">
            {{ row.name }}
          </p>
          <p class="truncate text-sm text-ink-gray-6">
            {{ row.start_time }} to {{ row.end_time }}
          </p>
        </div>
        <Button
          variant="ghost"
          :label="`Edit ${row.name}`"
          @click="startEdit(row)"
        >
          Edit
        </Button>
      </div>
      <p
        v-if="!props.shiftTypes.length"
        class="px-4 py-6 text-sm text-ink-gray-6"
      >
        No shift types yet.
      </p>
    </div>

    <form
      v-if="editing"
      ref="formEl"
      class="surface-card elev-1 space-y-4 p-4"
      novalidate
      data-testid="settings-shift-type-form"
      @submit.prevent="submit"
    >
      <p
        v-if="summary"
        class="surface-alert p-3 text-sm"
        role="alert"
      >
        {{ summary }}
      </p>
      <div>
        <FormControl
          v-model="form.name"
          label="Name"
          :disabled="editing !== '__new__'"
          :required="editing === '__new__'"
          v-bind="aria('name')"
        />
        <p
          v-if="errors.name"
          :id="errorId('name')"
          class="mt-1 text-sm text-ink-red-4"
        >
          {{ errors.name }}
        </p>
      </div>
      <div class="grid grid-cols-2 gap-3">
        <div>
          <FormControl
            v-model="form.start_time"
            type="time"
            label="Start time"
            required
            v-bind="aria('start_time')"
          />
          <p
            v-if="errors.start_time"
            :id="errorId('start_time')"
            class="mt-1 text-sm text-ink-red-4"
          >
            {{ errors.start_time }}
          </p>
        </div>
        <div>
          <FormControl
            v-model="form.end_time"
            type="time"
            label="End time"
            required
            v-bind="aria('end_time')"
          />
          <p
            v-if="errors.end_time"
            :id="errorId('end_time')"
            class="mt-1 text-sm text-ink-red-4"
          >
            {{ errors.end_time }}
          </p>
        </div>
      </div>
      <FormControl
        v-model="form.begin_check_in_before_shift_start_time"
        type="number"
        label="Allow check-in this many minutes before the shift starts"
      />
      <FormControl
        v-model="form.allow_check_out_after_shift_end_time"
        type="number"
        label="Allow check-out this many minutes after the shift ends"
      />
      <p
        v-if="formError"
        class="surface-alert p-3 text-sm"
        role="alert"
      >
        {{ formError }}
      </p>
      <div class="flex items-center gap-2">
        <Button
          variant="solid"
          theme="blue"
          type="submit"
          :aria-disabled="save.loading ? 'true' : undefined"
          :aria-busy="save.loading ? 'true' : undefined"
        >
          {{ save.loading ? 'Saving…' : 'Save' }}
        </Button>
        <Button
          variant="ghost"
          @click="cancel"
        >
          Cancel
        </Button>
      </div>
    </form>
  </div>
</template>
