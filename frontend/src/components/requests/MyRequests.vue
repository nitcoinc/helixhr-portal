<script setup>
import { ref, computed, watch, nextTick, useId } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { createResource, Button, Dialog } from 'frappe-ui'
import RequestForm from '@/components/RequestForm.vue'
import SegmentedChips from '@/components/SegmentedChips.vue'
import SearchField from '@/components/SearchField.vue'
import AsyncState from '@/components/AsyncState.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import RequestThread from '@/components/requests/RequestThread.vue'
import AttachmentLink from '@/components/requests/AttachmentLink.vue'
import Icon from '@/components/Icon.vue'
import { apiRequest, attachToRequest } from '@/lib/api'
import { formatDate, formatDateTime } from '@/lib/dates'
import { markReadKeepalive } from '@/lib/unread'
import { useIsDesktop } from '@/lib/useIsDesktop'
import { CORRECTABLE_FIELDS } from '@/lib/profileCorrection'
import MaskedValue from '@/components/MaskedValue.vue'
import { focusNear } from '@/lib/focus'
import { isOwed, latestOnly, myRequestSections } from '@/lib/requests'
import { useDebouncedSearch } from '@/lib/useDebouncedSearch'
import { useSheetClose } from '@/lib/useSheetClose'
import { toPlainError } from '@/lib/errorMap'

// Plan 2026-10-17-001 U8 (R21, KTD14). The employee's workspace -- their own
// requests, the one they opened, and the new-request sheet -- moved out of
// `pages/Requests.vue` with its behaviour unchanged. The page's "New
// request" button calls the exposed `newRequest`.
const props = defineProps({
  name: { type: String, default: '' },
})

const route = useRoute()
const router = useRouter()

// P2-R22. A bounded first page with an explicit Show more, and one
// session-scoped read where the page used to send its own
// `frappe.client.get_list` with `limit_page_length: 0`. Open and Closed page
// on their own (per-group paging): each Show more grows only its group.
const PAGE = 20
const MAX_PAGE = 100
const groupLimits = ref({ open: PAGE, closed: PAGE })
// U6 / R13. The category chip is in the URL query so a link reproduces the
// view. `type`, not `category`: `?category=` already prefills the new-request
// form (Profile's correction link), and one key cannot mean both.
const categoryFilter = computed(() => route.query.type || '')
// U8 / ED-19: a subject search, asked of the server -- the list is paged,
// so filtering the rows already here would search one page.
const query = ref('')
const search = ref('')
const searchHintId = useId()
const requests = createResource({
  url: 'helixhr.api.get_my_requests',
  // A search, a chip, a Show more and the mark-read reload can overlap; every
  // one of them settles with the newest answer, so the list always matches
  // the limits and search on screen.
  resourceFetcher: latestOnly(apiRequest),
  makeParams: () => ({
    open_limit: groupLimits.value.open,
    closed_limit: groupLimits.value.closed,
    category: categoryFilter.value || undefined,
    q: search.value || undefined,
  }),
  auto: true,
})
// The server ignores a query under 2 characters (_REQUEST_SEARCH_MIN),
// so a shorter one asks the same question as none, and an unchanged one is
// not asked again.
const debounced = useDebouncedSearch((value) => {
  const next = value.trim().length >= 2 ? value.trim() : ''
  if (next === search.value) return
  search.value = next
  groupLimits.value = { open: PAGE, closed: PAGE }
  requests.reload()
})
watch(query, debounced.search)
watch(categoryFilter, () => {
  groupLimits.value = { open: PAGE, closed: PAGE }
  requests.reload()
})
const categoryChips = computed(() => requests.data?.counts?.categories || [])
const categoryOptions = computed(() => [
  { value: '', label: 'All' },
  ...categoryChips.value.map((chip) => ({ value: chip.name, label: chip.name, count: chip.count })),
])

function filterByCategory(category) {
  router.push({ name: route.name, params: route.params, query: { ...route.query, type: category || undefined } })
}

// The search shows once there is something to search (every request the
// employee has, whatever the chip or the search says).
const allCount = computed(() => categoryChips.value.reduce((sum, chip) => sum + chip.count, 0))

// Needs you / Open / Closed. Plan 2026-10-17-001 KTD12 (R19): "Needs you" is
// what the employee owes -- the request waits on them, or holds an unread
// message from the team -- the same rule Home applies. An unread status
// change (Done, Declined) is an update: it keeps its unread dot in its own
// Open or Closed group (ED-01, EP-04). The read state is still Frappe's own
// Notification Log (P2-KTD6); a message you have read stops needing you.
// The server groups, orders and counts over every matching request, so a
// request sent long ago and closed yesterday tops Closed even when twenty
// newer ones exist.
const groups = computed(() => myRequestSections(requests.data?.groups))
const listRegion = ref(null)
const growing = ref('')

/** Show more under one group: only that group grows, by a page, to 100.
 * Focus moves to the first row it revealed (else stays by the button), so
 * a keyboard user carries on where the new rows start -- unless they moved
 * on while it loaded, or a search or chip reset the list meanwhile. */
async function showMore(group) {
  if (growing.value) return
  const shown = group.rows.length
  const trigger = document.activeElement
  const limit = Math.min(MAX_PAGE, group.limit + PAGE)
  growing.value = group.key
  groupLimits.value = { ...groupLimits.value, [group.key]: limit }
  // A failed read shows in the list's own retry panel.
  await requests.reload().catch(() => {})
  growing.value = ''
  await nextTick()
  if (groupLimits.value[group.key] !== limit) return
  const active = document.activeElement
  if (active && active !== document.body && active !== trigger) return
  const root = listRegion.value?.$el
  if (!root) return
  const links = [...root.querySelectorAll(`[data-group="${group.key}"] [data-testid="request-row"] a`)]
  focusNear(links.slice(shown), 0, root.querySelector(`[data-testid="show-more-${group.key}"]`))
}

/** The row's second line: when it was sent, and the most recent thing that
 * has happened to it since. Only steps the record actually knows are
 * printed -- a request made before the portal started stamping them simply
 * says "Sent …". */
function meta(row) {
  const parts = [`Sent ${formatDate(row.creation)}`]
  if (row.closed_on) parts.push(`closed ${formatDate(row.closed_on)}`)
  else if (row.picked_up_on) {
    // Plan 2026-10-04-002 R4: the picker is named; a team-resolved request
    // without a resolvable picker falls back to the team label.
    parts.push(`picked up ${row.picked_up_by_name ? `by ${row.picked_up_by_name} ` : ''}on ${formatDate(row.picked_up_on)}`)
  }
  if (row.attachments) {
    parts.push(`${row.attachments} attachment${row.attachments === 1 ? '' : 's'}`)
  }
  return parts.join(' · ')
}

// --- the selected record ------------------------------------------------

// The list is bounded, so `/requests/<name>` has to be answerable on its own:
// a request reached from a notification or a bookmark is not necessarily on
// the page the list returned.
const detail = createResource({
  url: 'helixhr.api.get_my_request',
  makeParams: () => ({ name: props.name }),
  onSuccess: (data) => clearReadObligation(data),
})

const selected = computed(() => (props.name ? detail.data : null))

watch(
  () => props.name,
  (name) => {
    if (name) detail.fetch()
  },
  { immediate: true },
)

const thread = ref(null)

async function reloadRequest() {
  await Promise.allSettled([detail.fetch(), requests.reload()])
  // The detail region shows its skeleton while it reloads, so the box the
  // reply was typed in is gone; the new one takes focus once it is back.
  await nextTick()
  thread.value?.focusBox()
}

function closeDetail() {
  // Back to the list the detail was opened from (R9), keeping its filter.
  router.push({ name: 'Requests', query: categoryFilter.value ? { type: categoryFilter.value } : {} })
}

// --- clearing the obligation --------------------------------------------

const justMarkedRead = ref(false)

/**
 * P2-U8 step 5 / P2-R13. Opening the request *is* reading the reply, so the
 * notification that sent you here stops asking. The shell's badge moves in
 * the same interaction rather than at the next poll, and the list row leaves
 * "Needs you" without a second round trip to find that out.
 */
async function clearReadObligation(data) {
  justMarkedRead.value = false
  const pending = data?.unread_notifications || []
  if (!pending.length) return
  justMarkedRead.value = true
  const row = groups.value.flatMap((group) => group.rows).find((entry) => entry.name === data.name)
  const wasOwed = isOwed(row)
  if (row) {
    row.unread = false
    row.unread_reply = false
  }
  await markReadKeepalive('helixhr.api.mark_my_request_read', { name: data.name }, pending.length)
  // The server owns the grouping, so a row that stopped needing you moves to
  // its own group on the next read -- asked for once the write has landed.
  if (wasOwed && !isOwed(row)) requests.reload().catch(() => {})
}

// --- the request that was sent, and the file that wasn't ----------------

// A create that committed while its upload failed leaves one thing behind
// that no server can hold for us: the bytes. They stay here, keyed by the
// request they belong to, until the employee retries or leaves the page.
const pendingUpload = ref(null)
const uploadError = ref('')
const retrying = ref(false)

// Set when the create was answered from an earlier attempt's operation key
// (P2-AE7). The request on screen is the one that went through, and whatever
// was edited between the two presses of Send is not on it -- which the page
// has to say, because "we reused your earlier request" and "we made the
// request you just typed" otherwise render identically.
const reusedExisting = ref('')

const failedUpload = computed(() =>
  pendingUpload.value && pendingUpload.value.name === props.name ? pendingUpload.value : null,
)

async function retryUpload() {
  const pending = failedUpload.value
  if (!pending || retrying.value) return
  retrying.value = true
  uploadError.value = ''
  try {
    await attachToRequest(pending.file, { name: pending.name })
    pendingUpload.value = null
    detail.fetch()
    requests.reload()
  } catch (error) {
    uploadError.value = toPlainError(error, 'The file still didn’t upload.')
  } finally {
    retrying.value = false
  }
}


// --- asking ------------------------------------------------------------

const showForm = ref(!!route.query.subject || !!route.query.category)
const formRef = ref(null)
const sheet = useSheetClose({ open: showForm, dirty: () => !!formRef.value?.dirty })
// Plan 2026-10-17-001 U4: "Ask HR" sends this same prefill while the page is
// already open, which reuses this component rather than mounting it again.
watch(
  () => route.query.subject || route.query.category,
  (prefill) => {
    if (prefill) showForm.value = true
  },
)

function newRequest() {
  showForm.value = true
}

/**
 * The sheet is finished either way: the request exists. When its file
 * failed, the page keeps the bytes and opens the request so the truth --
 * "sent, the file didn't" -- is said on the record it is about, next to a
 * Retry upload that targets that same request (P2-R18, P2-AE7).
 */
function onCreated({ name, created, uploadError: failure, pendingFile }) {
  showForm.value = false
  reusedExisting.value = created ? '' : name
  uploadError.value = failure || ''
  pendingUpload.value = failure && pendingFile ? { name, file: pendingFile } : null
  requests.reload()
  router.push({ name: 'RequestDetail', params: { name } })
}

// --- one URL, two shapes ------------------------------------------------

const isDesktop = useIsDesktop()

// The timeline. Three steps, and only the ones that happened are drawn --
// a step with no date is a step the record cannot vouch for.
const timeline = computed(() => {
  const request = selected.value
  if (!request) return []
  const list = [{ key: 'sent', label: 'Sent', at: request.creation }]
  if (request.picked_up_on) {
    list.push({
      key: 'picked-up',
      label: `Assigned to ${request.picked_up_by_name || request.handled_by_team || 'team'}`,
      at: request.picked_up_on,
    })
  }
  if (request.closed_on) {
    list.push({
      key: 'closed',
      label: 'Closed',
      at: request.closed_on,
    })
  }
  return list
})

const latestQuestion = computed(() => {
  const q = (selected.value?.thread || []).findLast((e) => e.kind === 'question')
  return q ? q.message : ''
})

defineExpose({ newRequest })
</script>

<template>
  <div>
    <div class="lg:flex lg:items-start lg:gap-6">
      <div
        v-show="!name || isDesktop"
        class="min-w-0 lg:flex-1"
      >
        <!-- U6 / R13. Category chips, counted over your own requests only;
           an inactive category you used before still has one. -->
        <SegmentedChips
          v-if="categoryChips.length > 1 || categoryFilter"
          class="mb-4"
          label="Filter requests by category"
          data-testid="request-category-chips"
          :options="categoryOptions"
          :model-value="categoryFilter"
          @update:model-value="filterByCategory"
        />
        <SearchField
          v-if="allCount || query"
          v-model="query"
          class="mb-4 sm:max-w-sm"
          label="Search your requests"
          placeholder="Part of a subject"
          maxlength="60"
          data-testid="request-search"
          :aria-describedby="searchHintId"
        />
        <!-- Always rendered: a live region inserted with its text already
             in it is often not announced. Only the text comes and goes. -->
        <p
          :id="searchHintId"
          class="text-sm text-ink-gray-6"
          :class="search ? '-mt-2 mb-4' : ''"
          role="status"
        >
          <span
            v-if="search"
            data-testid="request-search-hint"
          >Searching all your requests{{ categoryFilter ? ` in ${categoryFilter}` : '' }}, including closed.</span>
        </p>
        <!-- A refresh keeps the rows on screen: a search, a chip or a Show
             more redraws the list in place (KTD16) rather than swapping it
             for a skeleton and dropping focus. An empty list has no rows to
             keep, so it shows the skeleton again rather than empty-state
             copy written for the search that is being replaced. -->
        <AsyncState
          ref="listRegion"
          section="requests-list"
          :resource="requests"
          :loading="requests.loading && (!requests.data || groups.length === 0)"
          :aria-busy="requests.loading ? 'true' : 'false'"
          :empty="groups.length === 0"
          :empty-title="search ? 'No requests match' : 'No requests yet'"
          :empty-body="
            search
              ? 'Nothing open or closed matches. Try another word from the subject, or clear the search.'
              : 'Ask HR for a letter, a payroll correction, or anything else you need.'
          "
          :skeleton-rows="3"
        >
          <template #empty-action>
            <!-- Not the header's wording: with an empty list both are on
               screen at once, and two controls with the same accessible
               name is a duplicate rather than an affordance. -->
            <Button
              v-if="!search"
              variant="solid"
              theme="blue"
              @click="newRequest"
            >
              Send your first request
            </Button>
          </template>

          <section
            v-for="group in groups"
            :key="group.key"
            class="mb-6 last:mb-0"
            :aria-label="group.label"
            :data-group="group.key"
          >
            <h2 class="label mb-2">
              {{ group.label }}
            </h2>
            <ul class="space-y-2">
              <li
                v-for="row in group.rows"
                :key="row.name"
                class="surface-card elev-1 relative p-4"
                :class="row.name === name ? 'ring-2 ring-field' : ''"
                data-testid="request-row"
                :data-unread="row.unread ? '1' : '0'"
              >
                <div class="flex items-start justify-between gap-3">
                  <div class="min-w-0">
                    <p class="label flex items-center gap-2">
                      <!-- Tone plus a caption, never hue alone: the dot is
                         named for a screen reader. An unread update that
                         asks nothing of you keeps its own group (KTD12). -->
                      <span
                        v-if="row.unread"
                        class="inline-block h-2 w-2 shrink-0 rounded-full bg-field"
                        data-testid="unread-dot"
                      ><span class="sr-only">Unread</span></span>
                      {{ row.category }}
                    </p>
                    <!-- One link per row, stretched over the whole card. Two
                       nested interactive elements would be the alternative,
                       and that is neither valid markup nor navigable. -->
                    <!-- A subject wraps, so this link stays inline: the 44px
                       target is the stretched pseudo-element over the whole
                       card. `-my-2 inline-flex min-h-11` is for single-line
                       links only -- on two lines its negative margin pulled
                       the meta line up into the title (EP-01). -->
                    <router-link
                      class="break-words font-medium text-ink-gray-9 after:absolute after:inset-0 after:content-['']"
                      :class="row.unread ? 'font-semibold' : ''"
                      :to="{ name: 'RequestDetail', params: { name: row.name }, query: categoryFilter ? { type: categoryFilter } : {} }"
                    >
                      {{ row.subject }}
                    </router-link>
                    <p class="mt-0.5 text-sm text-ink-gray-5">
                      {{ meta(row) }}
                    </p>
                  </div>
                  <div class="flex shrink-0 items-center gap-2">
                    <StatusBadge
                      kind="request"
                      :status="row.status"
                      :team="row.handled_by_team"
                    />
                    <Icon
                      name="chevronRight"
                      size="h-4 w-4"
                      class="text-ink-gray-4"
                    />
                  </div>
                </div>

                <!-- The handling team's reply, attributed and quoted rather
                   than prefixed with a bare label, so a reply reads as
                   somebody having answered (R5: "IT" for an IT-routed
                   request, not a fixed "HR"). -->
                <div
                  v-if="row.hr_note"
                  class="surface-inset mt-3 flex gap-3 p-3"
                >
                  <span
                    class="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-field text-xs font-bold text-signal"
                    aria-hidden="true"
                  >{{ row.handled_by_team || 'HR' }}</span>
                  <div class="min-w-0">
                    <p class="text-sm font-medium text-ink-gray-9">
                      {{ row.handled_by_team || 'HR' }}
                      <template v-if="row.replied_on">
                        <span class="font-normal text-ink-gray-5">·
                          {{ formatDate(row.replied_on) }}</span>
                      </template>
                    </p>
                    <p class="mt-0.5 text-sm text-ink-gray-7">
                      {{ row.hr_note }}
                    </p>
                  </div>
                </div>
              </li>
            </ul>
            <!-- Open and Closed page on their own, to 100. Needs you already
                 lists every owed request up to that cap, so it has none. -->
            <div
              v-if="group.more && group.limit < MAX_PAGE"
              class="mt-3 text-center"
            >
              <Button
                class="min-h-11"
                variant="ghost"
                :data-testid="`show-more-${group.key}`"
                :loading="growing === group.key"
                :disabled="!!growing && growing !== group.key"
                @click="showMore(group)"
              >
                Show {{ Math.min(group.more, PAGE) }} more
                <span class="sr-only">{{ group.label.toLowerCase() }} requests</span>
              </Button>
            </div>
            <!-- At the 100 cap the rest stay unlisted; say so, and how to
                 reach them. -->
            <p
              v-else-if="group.more"
              class="mt-3 text-center text-sm text-ink-gray-6"
              :data-testid="`more-capped-${group.key}`"
            >
              Showing {{ group.rows.length }} of {{ group.rows.length + group.more }}. Search to find older ones.
            </p>
          </section>
        </AsyncState>
      </div>

      <!-- The selected request. Written once and shaped twice: a full-width
           panel with a way back on a phone, a 384px column beside the list at
           lg:. Same URL either way (KTD5). -->
      <aside
        v-if="name"
        class="min-w-0 lg:w-96 lg:shrink-0"
      >
        <div
          v-show="!isDesktop"
          class="mb-3"
        >
          <Button
            variant="ghost"
            @click="closeDetail"
          >
            <template #prefix>
              <Icon
                name="chevronLeft"
                size="h-4 w-4"
              />
            </template>
            Requests
          </Button>
        </div>

        <AsyncState
          section="request-detail"
          :resource="detail"
          :empty="!detail.data"
          empty-title="That request isn't here"
          empty-body="It may have been removed."
          skeleton="block"
          skeleton-height="h-64"
        >
          <template #error-title>
            We couldn't load this request
          </template>

          <article
            v-if="selected"
            class="surface-card elev-1 p-4"
            aria-label="Request"
          >
            <!-- Plan 2026-10-16-001 R11: Needs your reply banner for employee -->
            <div
              v-if="selected.status === 'Waiting on Employee'"
              class="mb-4 rounded-lg border border-amber-300 bg-amber-50 p-4"
              data-testid="needs-reply-banner"
            >
              <div class="flex items-start gap-3">
                <span class="rounded-full bg-amber-200 p-1 text-amber-800">
                  <Icon
                    name="notifications"
                    size="h-4 w-4"
                  />
                </span>
                <div class="min-w-0 flex-1">
                  <h3 class="text-sm font-semibold text-amber-900">
                    Needs your reply
                  </h3>
                  <p
                    v-if="latestQuestion"
                    class="mt-1 text-sm font-medium italic text-amber-800"
                    data-testid="highlighted-question"
                  >
                    “{{ latestQuestion }}”
                  </p>
                  <p class="mt-1 text-xs text-amber-700">
                    Reply below to return this request to {{ selected.picked_up_by_name || selected.handled_by_team || 'the team' }}.
                  </p>
                </div>
              </div>
            </div>

            <!-- The idempotent retry, told truthfully. The record is the one
                 the first attempt made; a correction typed before the second
                 press of Send is not on it, and no later Send can apply it
                 (P2-AE7). -->
            <p
              v-if="reusedExisting === selected.name"
              class="surface-alert mb-3 p-3 text-sm"
              data-testid="request-reused"
              role="status"
            >
              Your earlier request went through — this is it. Anything you
              changed since was not applied. Ask a follow-up if you need to
              correct it.
            </p>

            <p class="label">
              {{ selected.category }} · {{ selected.name }}
            </p>
            <div class="mt-1 flex flex-wrap items-start justify-between gap-2">
              <h2 class="type-section font-heading text-ink-gray-9">
                {{ selected.subject }}
              </h2>
              <StatusBadge
                kind="request"
                :status="selected.status"
                :team="selected.handled_by_team"
              />
            </div>

            <section class="mt-4">
              <h3 class="label">
                You wrote
              </h3>
              <p
                v-if="selected.details"
                class="mt-1 whitespace-pre-line text-sm text-ink-gray-7"
              >
                {{ selected.details }}
              </p>
              <p
                v-else
                class="mt-1 text-sm text-ink-gray-5"
              >
                You sent this with no extra details.
              </p>
              <!-- Plan 2026-10-02-001 U14: a structured correction's new value,
                   masked and read-only -- the full value never comes back. -->
              <p
                v-if="selected.correction_field"
                class="mt-2 text-sm text-ink-gray-7"
                data-testid="request-correction"
              >
                New {{ CORRECTABLE_FIELDS[selected.correction_field] || selected.correction_field }}:
                <MaskedValue
                  class="tabular text-ink-gray-9"
                  :value="selected.correction_proposed_masked || ''"
                />
                <template v-if="selected.profile_change_count > 1">
                  and <span class="tabular">{{ selected.profile_change_count - 1 }}</span> more
                </template>
              </p>

              <ul
                v-if="selected.attachments.length"
                class="mt-3 flex flex-wrap gap-2"
              >
                <li
                  v-for="attachment in selected.attachments"
                  :key="attachment.name"
                >
                  <AttachmentLink :attachment="attachment" />
                </li>
              </ul>

              <!-- The truthful partial failure. The request is on screen, so
                   nothing here says it failed: what failed was the file, and
                   Retry upload sends it to *this* request (P2-AE7). -->
              <div
                v-if="failedUpload"
                class="surface-alert mt-3 p-3"
                data-testid="upload-failed"
                role="alert"
              >
                <p class="text-sm font-medium">
                  {{ failedUpload.file.name }} didn’t upload
                </p>
                <p class="mt-0.5 text-sm">
                  Your request was sent; only the file failed.
                </p>
                <p
                  v-if="uploadError"
                  class="mt-0.5 text-sm"
                >
                  {{ uploadError }}
                </p>
                <Button
                  class="mt-2"
                  variant="outline"
                  :loading="retrying"
                  @click="retryUpload"
                >
                  Retry upload
                </Button>
              </div>
            </section>

            <section
              v-if="selected.hr_note || selected.hr_attachments.length"
              class="mt-4 border-t border-outline-gray-1 pt-4"
            >
              <h3 class="label">
                {{ selected.handled_by_team || 'HR' }} replied
              </h3>
              <div class="mt-2 flex gap-3">
                <span
                  class="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-field text-xs font-bold text-signal"
                  aria-hidden="true"
                >{{ selected.handled_by_team || 'HR' }}</span>
                <div class="min-w-0 flex-1">
                  <p class="text-sm font-medium text-ink-gray-9">
                    {{ selected.handled_by_team || 'HR' }}
                    <template v-if="selected.replied_on">
                      <span class="font-normal text-ink-gray-5">·
                        {{ formatDateTime(selected.replied_on) }}</span>
                    </template>
                  </p>
                  <p
                    v-if="selected.hr_note"
                    class="mt-0.5 whitespace-pre-line text-sm text-ink-gray-7"
                  >
                    {{ selected.hr_note }}
                  </p>
                  <ul
                    v-if="selected.hr_attachments.length"
                    class="mt-2 flex flex-wrap gap-2"
                  >
                    <li
                      v-for="attachment in selected.hr_attachments"
                      :key="attachment.name"
                    >
                      <a
                        class="inline-flex min-h-11 items-center gap-2 rounded-full border border-outline-gray-2 px-3 text-sm text-ink-gray-8 hover:bg-surface-gray-2"
                        :href="attachment.file_url"
                        target="_blank"
                        rel="noopener noreferrer"
                      >
                        <Icon
                          name="requests"
                          size="h-4 w-4"
                          class="text-ink-gray-5"
                        />
                        {{ attachment.file_name }}
                      </a>
                    </li>
                  </ul>
                  <p
                    v-if="justMarkedRead"
                    class="mt-2 flex items-center gap-1.5 text-sm text-ink-gray-5"
                    data-testid="marked-as-read"
                  >
                    <Icon
                      name="approvals"
                      size="h-4 w-4"
                      class="text-ink-green-3"
                    />
                    Marked as read just now
                  </p>
                </div>
              </div>
            </section>

            <!-- P5-R10 / Plan 2026-10-15-003 KTD8: shared thread component. -->
            <RequestThread
              ref="thread"
              class="mt-4 border-t border-outline-gray-1 pt-4"
              :entries="selected.thread || []"
              :can-comment="!!selected.can_comment"
              :closed="!!selected.closed"
              :request-name="selected.name"
              :handler-name="selected.picked_up_by_name || selected.handled_by_team"
              :employee-name="selected.employee_name || ''"
              :expected-modified="selected.status === 'Waiting on Employee' ? selected.modified : null"
              :milestones="timeline"
              mode="employee"
              @posted="reloadRequest"
              @new-request="newRequest"
            />

            <div class="mt-4 border-t border-outline-gray-1 pt-4">
              <!-- A follow-up is a new request, carrying the subject it is
                   about. HR Request has no threading and inventing one here
                   would be a second conversation model (P2-U8 scope). -->
              <Button
                variant="subtle"
                @click="newRequest"
              >
                Ask a follow-up
              </Button>
            </div>
          </article>
        </AsyncState>
      </aside>
    </div>

    <Dialog
      :model-value="showForm"
      :options="{ title: 'New request' }"
      disable-outside-click-to-close
      @update:model-value="sheet.onUpdate"
    >
      <template #body-content>
        <RequestForm
          ref="formRef"
          :initial-category="route.query.category"
          :initial-subject="route.query.subject"
          :initial-details="route.query.details"
          :confirming="sheet.confirming.value"
          @created="onCreated"
          @cancel="sheet.requestClose"
          @keep="sheet.keep"
          @discard="sheet.discard"
        />
      </template>
    </Dialog>
  </div>
</template>
