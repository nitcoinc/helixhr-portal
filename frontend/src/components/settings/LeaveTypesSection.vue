<script setup>
import { computed, reactive, ref } from 'vue'
import { createResource, Dialog, FormControl, Button } from 'frappe-ui'
import { useFieldErrors } from '@/lib/fieldErrors'
import { useSheetClose } from '@/lib/useSheetClose'

// P5-KTD12: exactly the fields `LEAVE_TYPE_EDITABLE_FIELDS` names in
// helixhr/utils.py -- not the thirty HRMS ships on this form. U2 added the
// two HRMS actually enforces per request: the consecutive-days limit and
// allow_negative.
const props = defineProps({
  leaveTypes: { type: Array, required: true },
})
const emit = defineEmits(['saved'])

const RULES = [
  {
    field: 'is_carry_forward',
    label: 'Carry forward',
    hint: 'Unused days roll into the next leave period instead of expiring.',
  },
  {
    field: 'allow_negative',
    label: 'Allow balance to go below zero',
    hint: 'A request larger than the balance is sent with a warning instead of refused.',
  },
  { field: 'is_lwp', label: 'Leave without pay', hint: 'Time off under this type is unpaid.' },
  {
    field: 'helixhr_hr_approves',
    label: 'HR approves',
    hint: "HR decides requests of this type, not the employee's line manager.",
  },
]

const editing = ref(null)
const form = reactive({
  leave_type_name: '',
  max_leaves_allowed: 0,
  max_continuous_days_allowed: 0,
  allow_negative: false,
  is_carry_forward: false,
  is_lwp: false,
  helixhr_hr_approves: false,
})
const formError = ref('')
const formEl = ref(null)
const { count, summary, errors, errorId, aria, ensure, reset: resetErrors, clearOnChange, focusFirst } =
  useFieldErrors('leave-type')
clearOnChange('leave_type_name', () => form.leave_type_name)

// P8-U5: the editor was one flat stack of five controls rendered *below*
// the whole list -- on a site with more than a screenful of leave types,
// clicking Edit on the last row opened a form the person had to scroll
// away to find, with nothing on screen saying which leave type it
// belonged to. A dialog titled with the leave type itself fixes both: it
// is never off-screen, and its own title is the "which one" answer.
const dialogOpen = computed({
  get: () => editing.value !== null,
  set: (value) => {
    if (!value) cancel()
  },
})
// Back closes the open sheet instead of leaving the page under it.
useSheetClose({ open: dialogOpen })
const dialogTitle = computed(() =>
  editing.value === '__new__' ? 'New leave type' : `Edit ${form.leave_type_name || 'leave type'}`,
)

function startCreate() {
  editing.value = '__new__'
  Object.assign(form, {
    leave_type_name: '',
    max_leaves_allowed: 0,
    max_continuous_days_allowed: 0,
    allow_negative: false,
    is_carry_forward: false,
    is_lwp: false,
    helixhr_hr_approves: false,
  })
  formError.value = ''
  resetErrors()
}

function startEdit(row) {
  editing.value = row.name
  Object.assign(form, {
    leave_type_name: row.leave_type_name,
    max_leaves_allowed: row.max_leaves_allowed || 0,
    max_continuous_days_allowed: row.max_continuous_days_allowed || 0,
    allow_negative: !!row.allow_negative,
    is_carry_forward: !!row.is_carry_forward,
    is_lwp: !!row.is_lwp,
    helixhr_hr_approves: !!row.helixhr_hr_approves,
  })
  formError.value = ''
  resetErrors()
}

function cancel() {
  editing.value = null
  formError.value = ''
}

const save = createResource({ url: 'helixhr.api.save_leave_type', method: 'POST' })

async function submit() {
  if (save.loading) return
  formError.value = ''
  const isNew = editing.value === '__new__'
  resetErrors()
  if (isNew) ensure('leave_type_name', form.leave_type_name, 'Give the leave type a name.')
  if (count.value) {
    await focusFirst(formEl)
    return
  }
  try {
    await save.submit({
      name: isNew ? form.leave_type_name : editing.value,
      leave_type_name: form.leave_type_name,
      max_leaves_allowed: form.max_leaves_allowed,
      max_continuous_days_allowed: form.max_continuous_days_allowed,
      allow_negative: form.allow_negative ? 1 : 0,
      is_carry_forward: form.is_carry_forward ? 1 : 0,
      is_lwp: form.is_lwp ? 1 : 0,
      helixhr_hr_approves: form.helixhr_hr_approves ? 1 : 0,
    })
    editing.value = null
    emit('saved')
  } catch (error) {
    formError.value = error?.messages?.[0] || 'Could not save that. Please try again.'
  }
}
</script>

<template>
  <div class="space-y-4">
    <div class="flex items-center justify-between">
      <h2 class="label">
        Leave types
      </h2>
      <Button
        variant="outline"
        @click="startCreate"
      >
        New leave type
      </Button>
    </div>

    <div class="surface-card elev-1 divide-y divide-outline-gray-1">
      <div
        v-for="row in props.leaveTypes"
        :key="row.name"
        class="flex items-center justify-between gap-3 px-4 py-3"
        data-testid="settings-leave-type-row"
      >
        <div class="min-w-0">
          <p class="truncate font-medium text-ink-gray-9">
            {{ row.leave_type_name }}
          </p>
          <p class="truncate text-sm text-ink-gray-6">
            Up to {{ row.max_leaves_allowed || 0 }} days per period
            <template v-if="row.max_continuous_days_allowed">
              · at most {{ row.max_continuous_days_allowed }} in one request
            </template>
          </p>
        </div>
        <Button
          variant="ghost"
          :label="`Edit ${row.leave_type_name}`"
          @click="startEdit(row)"
        >
          Edit
        </Button>
      </div>
      <p
        v-if="!props.leaveTypes.length"
        class="px-4 py-6 text-sm text-ink-gray-6"
      >
        No leave types yet.
      </p>
    </div>

    <Dialog
      v-model="dialogOpen"
      :options="{ title: dialogTitle, size: 'md' }"
      disable-outside-click-to-close
    >
      <template #body-content>
        <!-- Save sits in the dialog's actions slot, outside this form, so it
             submits by `form` id. -->
        <form
          id="settings-leave-type-editor"
          ref="formEl"
          class="space-y-4"
          novalidate
          data-testid="settings-leave-type-form"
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
              v-model="form.leave_type_name"
              label="Name"
              :disabled="editing !== '__new__'"
              :required="editing === '__new__'"
              v-bind="aria('leave_type_name')"
            />
            <p
              v-if="errors.leave_type_name"
              :id="errorId('leave_type_name')"
              class="mt-1 text-sm text-ink-red-4"
            >
              {{ errors.leave_type_name }}
            </p>
          </div>
          <FormControl
            v-model="form.max_leaves_allowed"
            type="number"
            label="Most days allocated per leave period"
          />
          <FormControl
            v-model="form.max_continuous_days_allowed"
            type="number"
            label="Longest single request, in days"
            aria-describedby="leave-type-max-continuous-hint"
          >
            <template #description>
              <p
                id="leave-type-max-continuous-hint"
                class="text-p-xs text-ink-gray-6"
              >
                0 = no limit.
              </p>
            </template>
          </FormControl>

          <!-- Each sentence is a native label plus a linked hint: frappe-ui's
               checkbox FormControl drops `description`, and a hint with no id
               is not read with the control. -->
          <div class="space-y-1 border-t border-outline-gray-1 pt-4">
            <h3 class="text-sm font-medium text-ink-gray-8">
              Rules
            </h3>
            <div
              v-for="rule in RULES"
              :key="rule.field"
            >
              <label class="flex min-h-11 items-center gap-2 text-sm text-ink-gray-8">
                <input
                  v-model="form[rule.field]"
                  type="checkbox"
                  class="size-4"
                  :aria-describedby="`leave-type-${rule.field}-hint`"
                >
                {{ rule.label }}
              </label>
              <p
                :id="`leave-type-${rule.field}-hint`"
                class="pl-6 text-xs text-ink-gray-6"
              >
                {{ rule.hint }}
              </p>
            </div>
          </div>

          <p
            v-if="formError"
            class="surface-alert p-3 text-sm"
            role="alert"
          >
            {{ formError }}
          </p>
        </form>
      </template>
      <template #actions>
        <div class="flex items-center gap-2">
          <Button
            variant="solid"
            theme="blue"
            type="submit"
            form="settings-leave-type-editor"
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
      </template>
    </Dialog>
  </div>
</template>
