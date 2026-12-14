<script setup>
import { ref, computed, watch } from 'vue'
import { createResource, FormControl, Button } from 'frappe-ui'
import AsyncState from '@/components/AsyncState.vue'
import SheetActions from '@/components/SheetActions.vue'
import { attachToRequest } from '@/lib/api'
import { useFieldErrors } from '@/lib/fieldErrors'
import { toPlainError } from '@/lib/errorMap'

// P2-U8. The new-request sheet.
//
// Two things about it are contracts rather than styling:
//
//   * **One key per attempt.** `crypto.randomUUID()` runs once when an
//     attempt begins, and the same key rides every retry of that attempt. A
//     create whose response was lost therefore returns the request it already
//     made instead of making a second one (P2-AE7). A deliberate new
//     submission -- after a refusal the server actually answered, or after a
//     key collision -- gets a new key, because it is a new request.
//   * **Two steps, told apart.** Creating the request and attaching the file
//     are separate observable outcomes. When the request commits and the
//     upload fails, this reports the request as *sent* and hands the file back
//     to the page so the detail view can offer Retry upload. Saying "couldn't
//     send" about a record that exists is the defect this replaces (P2-R18).
const props = defineProps({
  initialCategory: { type: String, default: '' },
  initialSubject: { type: String, default: '' },
  // Plan 2026-09-29-001 U4: Profile's correction dialog starts the request
  // with the field and the value on screen. Passed as a prop, never through
  // the URL, so profile values stay out of browser history and access logs.
  initialDetails: { type: String, default: '' },
  /** The host's discard prompt is showing (see `useSheetClose`). */
  confirming: { type: Boolean, default: false },
})
const emit = defineEmits(['created', 'cancel', 'keep', 'discard'])

// P5-R1: categories are app records. HR can add or retire one without a
// frontend deploy; the server validates the selected name again on submit.
const categories = createResource({
  url: 'helixhr.api.get_request_categories',
  auto: true,
})
const categoryOptions = computed(() => categories.data || [])

// The rule, stated up front on the sheet and enforced by
// `helixhr.api.attach_to_my_request`. Both numbers come from one place here
// so the sentence and the check cannot drift apart in the copy.
const MAX_MB = 10

// P2-U9 step 5. The exact five types `helixhr.utils.validate_portal_upload`
// accepts, by extension *and* by content. This attribute only filters the
// file picker -- it is a courtesy, never the boundary -- but a picker that
// offers something the server will refuse is a promise the app then breaks.
const ACCEPT = '.pdf,.png,.jpg,.jpeg,.docx,.xlsx'

const category = ref(props.initialCategory)
const subject = ref(props.initialSubject || '')

watch(
  categoryOptions,
  (options) => {
    // Nothing to reconcile against until the list has loaded: resetting on
    // the first, empty pass threw away every pre-selected category (a
    // `?category=` deep link, Profile's correction) before it could match.
    if (!options.length) return
    if (!options.some((option) => option.name === category.value)) {
      category.value = options[0]?.name || ''
    }
  },
  { immediate: true },
)
const details = ref(props.initialDetails || '')
const file = ref(null)
const error = ref('')
const formEl = ref(null)
const { count, summary, errors, errorId, aria, attrs, ensure, reset, clearOnChange, focusFirst } =
  useFieldErrors('request')
clearOnChange('category', category)
clearOnChange('subject', subject)

// What a stray close would lose. A chosen file counts: it cannot be restored
// from the page, only picked again.
const dirty = computed(
  () => subject.value !== (props.initialSubject || '') || details.value !== (props.initialDetails || '') || !!file.value,
)
defineExpose({ dirty })

/** A v4 UUID. `crypto.randomUUID` needs a secure context, which the portal
 * always has in production and on localhost; the fallback keeps a plain-HTTP
 * LAN deployment from losing the idempotency guarantee entirely. */
function newOperationKey() {
  if (typeof crypto !== 'undefined' && crypto.randomUUID) return crypto.randomUUID()
  const bytes = new Uint8Array(16)
  crypto.getRandomValues(bytes)
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
}

const operationKey = ref(newOperationKey())
// Set by an ambiguous failure. From that moment the request may already
// exist, and the retry's payload is ignored by design -- the server answers
// the key, not the body. So the fields stop being editable: an employee who
// fixes a typo and presses Send again would otherwise watch the correction
// vanish with no way to apply it, Send being the only write path there is.
const frozen = ref(false)
// Set when the server gave a real verdict on the last attempt: the request
// was refused and nothing was written, so the next press of Send is a fresh
// attempt and takes a fresh key. An *ambiguous* failure sets nothing, which
// is what makes its retry idempotent.
const rotateBeforeNextSend = ref(false)

const create = createResource({ url: 'helixhr.api.create_my_request', method: 'POST' })
const uploading = ref(false)

// One busy flag over both steps. Send ignores a press while either is in
// flight (it stays focusable, `aria-disabled`), so a second press cannot start a second create against the same key or a
// second upload against the same request.
const busy = computed(() => create.loading || uploading.value)
// The send button names who receives the request: IT / Asset goes to the
// IT Team, every other category to HR (`sends_to` from the server).
const sendLabel = computed(() => {
  const option = categoryOptions.value.find((row) => row.name === category.value)
  return `Send to ${option?.sends_to || 'HR'}`
})

function onFileChange(e) {
  file.value = e.target.files?.[0] || null
}

function plainError(e, fallback) {
  return toPlainError(e, fallback)
}

// A reverse proxy that gives up on a slow POST answers 408 (Request Timeout)
// or, on nginx, 499 (client closed) -- while the request may well have
// committed behind it. Both sit under 500 and used to read as a verdict, so
// the retry carried a *fresh* key and created exactly the duplicate the
// operation key exists to prevent (P2-AE7).
const AMBIGUOUS_STATUS = [408, 499]

/** Did the server actually answer? A network drop, a proxy timeout or a 5xx
 * leaves the outcome unknown, and an unknown outcome must reuse the key. */
function isAmbiguous(e) {
  const status = e?.response?.status
  return !status || status >= 500 || AMBIGUOUS_STATUS.includes(status)
}

async function submit() {
  if (busy.value) return
  error.value = ''
  reset()
  ensure('category', category.value, 'Choose what it is about.')
  ensure('subject', subject.value, 'Add a subject.')
  if (count.value) {
    await focusFirst(formEl)
    return
  }

  if (rotateBeforeNextSend.value) {
    operationKey.value = newOperationKey()
    rotateBeforeNextSend.value = false
  }

  let created
  try {
    created = await create.submit({
      category: category.value,
      subject: subject.value.trim(),
      details: details.value.trim(),
      operation_key: operationKey.value,
    })
  } catch (e) {
    if (e?.exc_type === 'DuplicateEntryError') {
      // The key already belongs to somebody else's request. The server tells
      // us nothing about it, and the only thing to change is the key.
      operationKey.value = newOperationKey()
      // A fresh key is a fresh attempt, so the fields are the employee's
      // again -- nothing the old key wrote can be reused now.
      frozen.value = false
      error.value = `That didn’t go through. Press ${sendLabel.value} again.`
      return
    }
    if (isAmbiguous(e)) {
      // Nothing here clears the form, and from now on nothing may change it
      // either: the retry sends the key, and the key already has a payload.
      frozen.value = true
      error.value =
        'We didn’t hear back, so your request may already have gone through. ' +
        `Press ${sendLabel.value} again — it won’t send a second one.`
      return
    }
    rotateBeforeNextSend.value = true
    // Every field stays exactly as typed -- nothing here clears the form.
    error.value = plainError(e, 'Could not send your request. Please try again.')
    return
  }

  // From here the request exists. Whatever the upload does, this attempt
  // ends with the employee on that request.
  let uploadError = ''
  if (file.value) {
    uploading.value = true
    try {
      await attachToRequest(file.value, { name: created.name })
    } catch (e) {
      uploadError = plainError(e, 'The file didn’t upload.')
    } finally {
      uploading.value = false
    }
  }

  emit('created', {
    name: created.name,
    // False when the server answered this operation key from an earlier
    // attempt: the request on screen is that one, and anything typed since is
    // not on it. The page says so rather than reporting a plain success.
    created: created.created !== false,
    uploadError,
    // Handed back so Retry upload has the same bytes to send again. It lives
    // in memory only: after a reload the chip is gone, and the honest way to
    // add the file then is to attach it to the request again.
    pendingFile: uploadError ? file.value : null,
  })
}
</script>

<template>
  <form
    ref="formEl"
    class="space-y-5"
    novalidate
    @submit.prevent="submit"
  >
    <p
      v-if="summary"
      class="surface-alert p-3 text-sm"
      role="alert"
    >
      {{ summary }}
    </p>
    <AsyncState
      :resource="categories"
      section="request-categories"
      :empty="categoryOptions.length === 0"
      empty-title="No request categories are available"
      empty-body="Ask HR to add one before sending a request."
      skeleton="field"
      skeleton-height="h-28"
    >
      <!-- One of N: radios, so a screen reader hears "1 of 4" and the arrow keys
           move between them. The group takes focus (tabindex -1) when none is
           chosen on Send. -->
      <div
        role="radiogroup"
        aria-labelledby="request-category-label"
        aria-required="true"
        tabindex="-1"
        v-bind="attrs('category')"
      >
        <p
          id="request-category-label"
          class="label mb-2"
        >
          What is it about? <span
            class="text-ink-red-3"
            aria-hidden="true"
          >*</span>
        </p>
        <div class="grid grid-cols-2 gap-2">
          <label
            v-for="(option, index) in categoryOptions"
            :key="option.name"
            class="min-h-11 cursor-pointer rounded-lg border border-outline-gray-2 bg-surface-white p-3 text-left transition-colors duration-200 hover:bg-surface-gray-2 has-[:checked]:border-field has-[:checked]:ring-1 has-[:checked]:ring-field has-[:disabled]:cursor-not-allowed has-[:disabled]:opacity-60 has-[:focus-visible]:outline has-[:focus-visible]:outline-[3px] has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-ink-gray-9"
          >
            <input
              v-model="category"
              type="radio"
              name="request-category"
              class="sr-only"
              :value="option.name"
              :disabled="frozen"
              :aria-labelledby="`request-category-${index}-name`"
              :aria-describedby="`request-category-${index}-hint`"
            >
            <span
              :id="`request-category-${index}-name`"
              class="block font-medium text-ink-gray-9"
            >{{ option.category_name }}</span>
            <span
              :id="`request-category-${index}-hint`"
              class="mt-0.5 block text-sm text-ink-gray-6"
            >{{ option.hint }}</span>
          </label>
        </div>
        <p
          v-if="errors.category"
          :id="errorId('category')"
          class="mt-2 text-sm text-ink-red-4"
        >
          {{ errors.category }}
        </p>
      </div>
    </AsyncState>

    <div>
      <FormControl
        v-model="subject"
        type="text"
        label="Subject"
        required
        :disabled="frozen"
        v-bind="aria('subject')"
      />
      <p
        v-if="errors.subject"
        :id="errorId('subject')"
        class="mt-1 text-sm text-ink-red-4"
      >
        {{ errors.subject }}
      </p>
    </div>
    <FormControl
      v-model="details"
      type="textarea"
      label="Details"
      placeholder="What do you need, and by when?"
      :disabled="frozen"
    />

    <div>
      <label
        class="label mb-1 block"
        for="request-attachment"
      >Attachment (optional)</label>
      <input
        id="request-attachment"
        type="file"
        class="block w-full text-sm text-ink-gray-7"
        :accept="ACCEPT"
        :disabled="frozen"
        @change="onFileChange"
      >
      <!-- The rule up front, because it is the server's rule: the same limits
           are enforced by helixhr.api.attach_to_my_request. -->
      <p class="mt-1 text-sm text-ink-gray-5">
        PDF, PNG or JPEG image, or a Word or Excel document ·
        up to <span class="tabular">{{ MAX_MB }}</span> MB
      </p>
    </div>

    <p
      v-if="error"
      class="surface-alert p-3 text-sm"
      role="alert"
    >
      {{ error }}
    </p>

    <SheetActions
      class="sticky bottom-0 -mx-1 border-t border-outline-gray-1 bg-surface-white px-1 py-3"
      :confirming="confirming"
      @keep="emit('keep')"
      @discard="emit('discard')"
    >
      <Button
        variant="solid"
        theme="blue"
        type="submit"
        :aria-disabled="busy ? 'true' : undefined"
        :aria-busy="busy ? 'true' : undefined"
      >
        {{ busy ? 'Sending…' : sendLabel }}
      </Button>
      <Button
        variant="subtle"
        type="button"
        @click="emit('cancel')"
      >
        Cancel
      </Button>
    </SheetActions>
  </form>
</template>
