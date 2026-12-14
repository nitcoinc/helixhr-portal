<script setup>
import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import { roundHours } from '@/lib/hours'
import { useFieldErrors } from '@/lib/fieldErrors'
import { useRoute, useRouter } from 'vue-router'
import { createResource, Button, Dialog, FormControl } from 'frappe-ui'
import WeekGrid from '@/components/WeekGrid.vue'
import MonthOverview from '@/components/MonthOverview.vue'
import PageHeader from '@/components/PageHeader.vue'
import TabBar from '@/components/TabBar.vue'
import AsyncState from '@/components/AsyncState.vue'
import StatusBadge from '@/components/StatusBadge.vue'
import Icon from '@/components/Icon.vue'
import {
  addCalendarDays,
  formatDate,
  formatDateRange,
  mondayOf,
  today,
  weekDates,
} from '@/lib/dates'
import { FULL_WEEK_HOURS as DEFAULT_FULL_WEEK_HOURS, WEEKDAYS, barHeight } from '@/lib/week'
import { TONE } from '@/lib/statusBadge'
import { copyWeekNote, copyWeekRows } from '@/lib/copyWeek'
import { useIsDesktop } from '@/lib/useIsDesktop'
import { toPlainError } from '@/lib/errorMap'

// P2-U6 / P2-R12 / P2-AE5. `/timesheet` and `/timesheet/:weekStart` are the
// same component: the week is a route parameter, so refresh and browser Back
// land on the same week, Home's sent-back row opens *that* week, and a Past
// weeks row opens the week it is about rather than the current one.
const props = defineProps({
  weekStart: { type: String, default: '' },
})

const router = useRouter()
const route = useRoute()
// U9 (EP-02): the phone shape puts the week first and folds the month under
// it; desktop keeps the month strip on top as the one week navigator.
const isDesktop = useIsDesktop()

// P2-AE3, and the defect this page carried until now: the week was computed
// with `new Date('YYYY-MM-DD')` and read back with `.getDay()`/`.getDate()`,
// which parses a calendar date as a UTC instant and reads it in host-local
// time -- so an employee west of Greenwich opened the *previous* week. There
// is one calendar module (lib/dates.js) and this page now uses it.
const monday = computed(() => mondayOf(props.weekStart || today()))

const week = createResource({
  url: 'helixhr.api.get_my_week',
  makeParams: () => ({ week_start: monday.value }),
  auto: true,
})

const projects = createResource({
  url: 'helixhr.api.get_my_projects',
  auto: true,
})

// --- the model ----------------------------------------------------------
//
// One model feeds both layouts (P2-U6 step 9): a *line* is a project + task,
// carrying an hours map and a notes map, both keyed by calendar date. The
// phone renders the selected day's slice of it; the desktop renders it
// whole. Nothing is duplicated between the two, so nothing can drift
// between them.
//
// P7-U7 / KTD7: the note used to be part of a line's identity (project +
// task + note), which forced one note across the whole week -- two days
// with different notes could never share a line, so the grid silently
// dropped one of them. The note is now per day, carried beside `hours` the
// same way, and dropped from the grouping key entirely.

const lines = ref([])
const selectedDate = ref(today())
const error = ref('')
const savedAt = ref(null)
const submitting = ref(false)
const confirmCopy = ref(false)
// U9 / KTD9: what the last copy left out, in one line. Cleared by the next
// copy and by moving to another week.
const copyNote = ref('')

let nextLineId = 0
/** Stable client identity, so Vue keys never fall back to the array index
 * (P2-U6 step 6): removing the first row otherwise re-keys every row under
 * it and moves the focus and the typed value with it. */
function newLine(fields = {}) {
  nextLineId += 1
  return { id: `line-${nextLineId}`, project: '', task: '', hours: {}, notes: {}, ...fields }
}

/** Server rows are one row per project/task *per day*; a line is the same
 * booking across the week. Two server rows that agree on project and task
 * and fall on the same day are summed -- the portal cannot create that, but
 * a timesheet edited in Desk can. The note travels with its own row's date;
 * a duplicate row on the same day keeps the first note seen, the same rule
 * `hours` already applied to its own value before this change. */
function linesFrom(rows, weekMonday) {
  const found = new Map()
  const inWeek = new Set(weekDates(weekMonday))
  for (const row of rows || []) {
    if (!inWeek.has(row.date)) continue
    const key = [row.project || '', row.task || ''].join(' | ')
    if (!found.has(key)) {
      found.set(key, newLine({ project: row.project || '', task: row.task || '' }))
    }
    const line = found.get(key)
    line.hours[row.date] = roundHours((line.hours[row.date] || 0) + Number(row.hours || 0))
    if (line.notes[row.date] === undefined) line.notes[row.date] = row.note || ''
  }
  return [...found.values()]
}

/** What the server is asked to store: only days that carry real hours. A
 * line added but not filled in is a state of the editor, not of the week.
 * A day with a note but no hours is likewise never sent -- the note map
 * only ever contributes to a row that `hours` already produced. */
function serialize() {
  const rows = []
  for (const line of lines.value) {
    for (const [date, hours] of Object.entries(line.hours)) {
      if (!hours) continue
      rows.push({
        date,
        project: line.project,
        task: line.task || '',
        hours,
        note: line.notes[date] || '',
      })
    }
  }
  return rows
}

let savedSnapshot = '[]'
function snapshot() {
  return JSON.stringify(serialize())
}

const isDirty = computed(() => snapshot() !== savedSnapshot)

function dayTotal(iso) {
  return roundHours(lines.value.reduce((sum, line) => sum + (line.hours[iso] || 0), 0))
}

const days = computed(() =>
  weekDates(monday.value).map((iso, index) => ({
    iso,
    weekday: WEEKDAYS[index],
    dayOfMonth: Number(iso.split('-')[2]),
    label: formatDate(iso),
    isWeekend: index >= 5,
    total: dayTotal(iso),
  })),
)

// The phone day picker's tabs. The weekend tint steps aside for the
// selected day's own highlight.
const dayTabs = computed(() =>
  days.value.map((day) => ({
    ...day,
    key: day.iso,
    ariaLabel: `${day.weekday} ${day.dayOfMonth}, ${day.total} hours`,
    class: day.isWeekend && day.iso !== selectedDate.value ? 'bg-field-deep/50' : '',
  })),
)

const weekTotal = computed(() => roundHours(days.value.reduce((sum, day) => sum + day.total, 0)))

function loadFromServer() {
  lines.value = linesFrom(accepted.value?.timesheet?.rows, monday.value)
  savedSnapshot = snapshot()
  error.value = ''
  if (!days.value.some((day) => day.iso === selectedDate.value)) {
    const now = today()
    selectedDate.value = days.value.some((day) => day.iso === now) ? now : monday.value
  }
}
// frappe-ui keeps whichever response landed last, so two quick week changes
// can leave `week.data` on the earlier week. Everything on screen, and every
// write, reads `accepted`: the last answer that names the week on screen.
const accepted = ref(null)
watch(
  () => week.data,
  (data) => {
    if (data?.week_start !== monday.value) return
    accepted.value = data
    loadFromServer()
  },
)
watch(monday, () => {
  accepted.value = null
  savedAt.value = null
  copyNote.value = ''
  week.reload()
})

// The month overview (plan 2026-10-05-001 U5) lives in MonthOverview.vue;
// these refs only let a week action reload it. Two refs because it renders
// in a different place per layout (U9), and only one exists at a time.
const monthOverview = ref(null)
const monthSummary = ref(null)

/** The week and the month both move after any action on the week. */
async function reloadWeek() {
  await week.reload()
  monthOverview.value?.reload()
  monthSummary.value?.reload()
}

function addLine(date) {
  const line = newLine()
  if (date) line.hours[date] = 0
  lines.value.push(line)
}

function removeLine({ id, date }) {
  const line = lines.value.find((row) => row.id === id)
  if (!line) return
  // Removing a row on the phone removes it from *that day*; a line still
  // booked on other days is not deleted out from under them.
  if (date) {
    delete line.hours[date]
    delete line.notes[date]
  }
  if (!date || !Object.keys(line.hours).length) {
    lines.value = lines.value.filter((row) => row.id !== id)
  }
}

function setHours({ id, date, value }) {
  const line = lines.value.find((row) => row.id === id)
  if (!line) return
  line.hours[date] = Number.isFinite(value) ? Math.min(24, Math.max(0, roundHours(value))) : 0
}

function updateLine({ id, field, value }) {
  const line = lines.value.find((row) => row.id === id)
  if (!line) return
  line[field] = value
  // A task belongs to a project; changing the project cannot leave the old
  // one's task behind, which the server would refuse anyway (P2-U6 step 5).
  if (field === 'project') line.task = ''
}

/** The note is per day (P7-U7), so it is set independently of `updateLine`
 * -- an empty string is a deliberate value here (clearing a note), not a
 * falsy one to skip. */
function setNote({ id, date, value }) {
  const line = lines.value.find((row) => row.id === id)
  if (!line) return
  line.notes[date] = value
}

/** "Same projects as Wednesday? Copy them." Hours and *that day's* note
 * come with it; nothing about approval does. Before P7-U7 the note lived on
 * the line, not the day, so it rode along by accident -- now it has to be
 * copied explicitly, from the source day, or a copy would silently drop it. */
function copyDay(fromIso) {
  for (const line of lines.value) {
    const hours = line.hours[fromIso]
    if (hours) {
      line.hours[selectedDate.value] = hours
      line.notes[selectedDate.value] = line.notes[fromIso] || ''
    }
  }
}

// --- copy previous week -------------------------------------------------

const previousMonday = computed(() => addCalendarDays(monday.value, -7))
const previousWeek = createResource({ url: 'helixhr.api.get_my_week' })
const thisWeekDays = createResource({ url: 'helixhr.api.get_my_week' })

/** Projects are a precondition, not a nicety: the copy drops rows whose
 * project or task is no longer open, which it cannot tell before
 * `get_my_projects` answers (KTD9). */
const projectsLoaded = computed(() => Array.isArray(projects.data))

async function copyPreviousWeek() {
  confirmCopy.value = false
  error.value = ''
  copyNote.value = ''
  try {
    // Both weeks' days off (`non_working` is opt-in). This week's is best
    // effort: a failed read skips no day, as a missing map always has.
    const [data, target] = await Promise.all([
      previousWeek.submit({ week_start: previousMonday.value, include_non_working: 1 }),
      thisWeekDays.submit({ week_start: monday.value, include_non_working: 1 }).catch(() => null),
    ])
    const rows = data?.timesheet?.rows || []
    if (!rows.length) {
      error.value = 'There is nothing in last week to copy.'
      return
    }
    // KTD9: drop what can no longer be booked and the days nobody is
    // expected at work this week; lib/copyWeek.js holds the rules.
    const copied = copyWeekRows({
      rows,
      projects: projects.data,
      targetMonday: monday.value,
      targetNonWorking: target?.non_working,
      sourceNonWorking: data?.non_working,
    })
    copyNote.value = copyWeekNote(copied.skipped)
    // Everything skipped: the week keeps what it had rather than being
    // replaced by nothing.
    if (copied.rows.length) lines.value = linesFrom(copied.rows, monday.value)
  } catch (e) {
    error.value = toPlainError(e, 'Could not read last week.')
  }
}

/** Copying over a week that already has rows is destructive, so it asks
 * first (P2-U6 scenario 3). An empty week just fills. */
function startCopyPreviousWeek() {
  if (!projectsLoaded.value) return
  if (serialize().length) confirmCopy.value = true
  else copyPreviousWeek()
}

// --- state, validation, actions -----------------------------------------

const workflowState = computed(() => accepted.value?.timesheet?.workflow_state)
const isReadOnly = computed(
  () =>
    !!workflowState.value &&
    workflowState.value !== 'Draft' &&
    workflowState.value !== 'Sent Back',
)
const approverName = computed(() => accepted.value?.approver_name || '')

// The server's answer, the same one Past weeks reads. It used to be a literal
// 40 here and `full_week_hours` there, which is two answers to one question.
const fullWeekHours = computed(() => accepted.value?.full_week_hours ?? DEFAULT_FULL_WEEK_HOURS)

// The manager's reason arrives with the week itself. It used to be read here
// with `frappe.client.get_list` on Comment, which the Employee Self Service
// role cannot read: the call 403'd every time, so the page told the employee
// their week was sent back and never told them why.
const rejectionComment = computed(() => accepted.value?.timesheet?.rejection_comment)

/** Said before Save is pressed rather than after the server refuses, in the
 * same words the server uses (P2-U6 step 3). The server still decides. */
const issues = computed(() => {
  const found = []
  if (lines.value.some((line) => !line.project && Object.values(line.hours).some(Boolean))) {
    found.push('Every row needs a project.')
  }
  for (const day of days.value) {
    if (day.total > 24) found.push(`${day.weekday} has more than 24 hours booked.`)
  }
  if (!serialize().length) found.push('Add some hours before saving this week.')
  return found
})

const canWrite = computed(
  () => !!accepted.value && !isReadOnly.value && !issues.value.length && !submitting.value,
)

const save = createResource({ url: 'helixhr.api.save_my_week', method: 'POST' })
const submit = createResource({ url: 'helixhr.api.submit_my_week', method: 'POST' })
const recall = createResource({ url: 'helixhr.api.recall_my_week', method: 'POST' })
const recalling = ref(false)

// --- change requests on approved weeks (plan 2026-10-04-003 U3) ----------

const changeRequest = computed(() => accepted.value?.change)
const declinedChange = computed(() => accepted.value?.declined_change)
const changeable = computed(() => accepted.value?.changeable)
const confirmChange = ref(false)
const changeComment = ref('')
const raisingChange = ref(false)
const withdrawingChange = ref(false)

const raiseChange = createResource({ url: 'helixhr.api.raise_timesheet_change', method: 'POST' })
const withdrawChange = createResource({
  url: 'helixhr.api.withdraw_timesheet_change',
  method: 'POST',
})

const changeCommentShort = computed(() => changeComment.value.trim().length < 10)
const changeForm = ref(null)
const { errors: changeErrors, errorId: changeErrorId, aria: changeAria, ensure: ensureChange, reset: resetChangeErrors, clearOnChange: clearChangeOnChange, focusFirst: focusChange } =
  useFieldErrors('timesheet-change')
clearChangeOnChange('comment', changeComment)
watch(confirmChange, (open) => open && resetChangeErrors())

async function sendChangeRequest() {
  if (raisingChange.value) return
  resetChangeErrors()
  if (!ensureChange('comment', !changeCommentShort.value, 'Say what should change, in at least ten characters.')) {
    await focusChange(changeForm)
    return
  }
  error.value = ''
  raisingChange.value = true
  try {
    await raiseChange.submit({
      week_start: monday.value,
      comment: changeComment.value,
      expected_modified: accepted.value?.timesheet?.modified || undefined,
    })
    confirmChange.value = false
    changeComment.value = ''
    await reloadWeek()
  } catch (e) {
    error.value = toPlainError(e, 'Could not send the request.')
  } finally {
    raisingChange.value = false
  }
}

async function withdrawChangeRequest() {
  if (!changeRequest.value) return
  error.value = ''
  withdrawingChange.value = true
  try {
    await withdrawChange.submit({ name: changeRequest.value.name })
    await reloadWeek()
  } catch (e) {
    error.value = toPlainError(e, 'Could not withdraw the request.')
  } finally {
    withdrawingChange.value = false
  }
}

/** Take a week that is still waiting for approval back (plan
 * 2026-10-04-003 U2, R5). The server refuses once the manager has decided;
 * the message it sends is what the employee sees. */
async function recallWeek() {
  error.value = ''
  recalling.value = true
  try {
    await recall.submit({
      week_start: monday.value,
      expected_modified: accepted.value?.timesheet?.modified || undefined,
    })
    await reloadWeek()
  } catch (e) {
    error.value = toPlainError(e, 'Could not recall this week.')
  } finally {
    recalling.value = false
  }
}

async function saveDraft() {
  if (!canWrite.value) return
  error.value = ''
  submitting.value = true
  try {
    await save.submit({ week_start: monday.value, rows: JSON.stringify(serialize()) })
    await reloadWeek()
    savedAt.value = Date.now()
  } catch (e) {
    error.value = toPlainError(e, 'Could not save. Please check your rows.')
  } finally {
    submitting.value = false
  }
}

/** Save and send, in one server call (P2-AE4).
 *
 * This used to be `await saveDraft()` followed by a direct
 * `frappe.model.workflow.apply_workflow` -- and `saveDraft` caught its own
 * error, so a refused save was swallowed and the *previously saved* rows
 * went to the manager. `helixhr.api.submit_my_week` does both inside one
 * transaction under one row lock, and refuses a stale `modified`, so a
 * second tap cannot produce a second transition either (P2-U6 scenario 7).
 */
async function submitWeek() {
  if (!canWrite.value) return
  error.value = ''
  submitting.value = true
  try {
    await submit.submit({
      week_start: monday.value,
      rows: JSON.stringify(serialize()),
      expected_modified: accepted.value?.timesheet?.modified || undefined,
    })
    await reloadWeek()
    savedAt.value = Date.now()
  } catch (e) {
    error.value = toPlainError(e, 'Could not send this week.')
  } finally {
    submitting.value = false
  }
}

function goToWeek(iso) {
  router.push({ name: 'TimesheetWeek', params: { weekStart: iso } })
}
function prevWeek() {
  goToWeek(addCalendarDays(monday.value, -7))
}
function nextWeek() {
  goToWeek(addCalendarDays(monday.value, 7))
}
function thisWeek() {
  goToWeek(mondayOf(today()))
}

// "Saved 2 min ago" has to keep being true while the page sits open, and a
// clock that only ticks on re-render is a clock that lies.
const now = ref(Date.now())
let ticker = null
onMounted(() => {
  ticker = setInterval(() => {
    now.value = Date.now()
  }, 30000)
})
onUnmounted(() => clearInterval(ticker))

// One banner per state at the top of the week (R1). Draft has none: the
// action bar already carries Save and Submit.
const banner = computed(() => {
  const state = workflowState.value
  const approver = approverName.value || 'your manager'
  if (state === 'Sent Back') {
    return {
      tone: TONE.sentBack,
      role: 'alert',
      title: 'Sent back',
      quote: rejectionComment.value,
      body: 'Fix it up and send it again.',
    }
  }
  if (state === 'Pending HR') {
    return {
      tone: TONE.waiting,
      title: 'With HR',
      body: "Your manager passed this week to HR. You can't change it until they decide.",
    }
  }
  if (state === 'Pending Approval') {
    return {
      tone: TONE.waiting,
      title: `Waiting for ${approver}`,
      body: 'You can take it back to change it.',
      action: { label: 'Recall week', loading: recalling.value, run: recallWeek },
    }
  }
  if (state !== 'Approved') return null
  if (changeRequest.value) {
    return {
      tone: TONE.waiting,
      title: 'Change requested',
      quote: changeRequest.value.comment,
      body: `Your request is with ${approver}.`,
      action: {
        label: 'Withdraw request',
        loading: withdrawingChange.value,
        run: withdrawChangeRequest,
      },
    }
  }
  const ask = changeable.value?.ok
    ? { label: 'Request a change', run: () => (confirmChange.value = true) }
    : null
  if (declinedChange.value) {
    return {
      tone: TONE.sentBack,
      title: 'Change request declined',
      quote: declinedChange.value.decision_note,
      body: `You asked: \u201c${declinedChange.value.comment}\u201d. The week stays as it was.`,
      note: changeable.value && !changeable.value.ok ? changeable.value.reason : '',
      action: ask,
    }
  }
  return {
    tone: TONE.done,
    title: 'Approved',
    body: ask ? 'Something wrong in this week? Ask to change it.' : changeable.value?.reason,
    action: ask,
  }
})

const savedLabel = computed(() => {
  if (isDirty.value) return 'Unsaved changes'
  if (!savedAt.value) return ''
  const minutes = Math.floor((now.value - savedAt.value) / 60000)
  return minutes < 1 ? 'Saved just now' : `Saved ${minutes} min ago`
})

</script>

<template>
  <div class="space-y-4">
    <PageHeader title="Timesheet">
      <template #actions>
        <router-link
          to="/timesheet/history"
          class="inline-flex min-h-11 items-center rounded px-3 text-sm font-medium text-ink-gray-8 hover:bg-surface-gray-3"
        >
          Past weeks
        </router-link>
      </template>
    </PageHeader>

    <MonthOverview
      v-if="isDesktop"
      ref="monthOverview"
      :monday="monday"
    />

    <AsyncState
      section="timesheet-week"
      :resource="week"
      :loading="week.loading || (!accepted && !week.error)"
      :empty="false"
      skeleton="field"
      skeleton-height="h-56"
    >
      <!-- The field block: the one anchored region on the page, and on a
           phone it *is* the day picker (P2-U6 step 8). It carries the week's
           identity, its status and its total, which is everything the
           employee needs to know before they touch a row. -->
      <section
        class="elev-2 overflow-hidden rounded-xl bg-field lg:hidden"
        aria-label="Week"
      >
        <div class="flex items-center justify-between px-1 py-2">
          <button
            class="flex h-11 w-11 shrink-0 cursor-pointer items-center justify-center rounded-md text-blue-100 hover:bg-white/10"
            type="button"
            aria-label="Previous week"
            @click="prevWeek"
          >
            <Icon name="chevronLeft" />
          </button>
          <div class="flex min-w-0 flex-wrap items-center justify-center gap-x-2">
            <span class="tabular text-center font-semibold text-white">
              {{ formatDateRange(monday, accepted?.week_end) }}
            </span>
            <StatusBadge
              v-if="workflowState"
              kind="timesheet"
              :status="workflowState"
            />
          </div>
          <button
            class="flex h-11 w-11 shrink-0 cursor-pointer items-center justify-center rounded-md text-blue-100 hover:bg-white/10"
            type="button"
            aria-label="Next week"
            @click="nextWeek"
          >
            <Icon name="chevronRight" />
          </button>
        </div>

        <TabBar
          v-model="selectedDate"
          variant="field"
          :tabs="dayTabs"
          label="Days this week"
          panel-id="timesheet-day"
        >
          <template #tab="{ tab: day, selected }">
            <span
              v-if="selected"
              class="absolute inset-x-0 top-0 h-0.5 bg-signal"
            />
            <!-- blue-300 reads 5.03:1 on the field but 3.19:1 on the selected
                 day's white/15 lift, so the selected day steps up one shade
                 (blue-200 there: 4.56:1). -->
            <span
              class="text-[length:min(0.6875rem,12px)] font-medium uppercase tracking-wide"
              :class="day.isWeekend && !selected ? 'text-blue-300' : 'text-blue-200'"
            >
              {{ day.weekday }}
            </span>
            <span class="tabular text-sm font-semibold text-white">{{ day.dayOfMonth }}</span>
            <span class="mt-1 flex h-14 w-full items-end justify-center">
              <span
                class="w-1/2 max-w-8 rounded-sm"
                :class="day.total ? 'bg-signal' : 'bg-transparent'"
                :style="{ height: `${barHeight(day.total)}%` }"
              />
            </span>
            <span
              class="tabular text-[0.6875rem]"
              :class="day.total ? 'text-blue-100' : selected ? 'text-blue-200' : 'text-blue-300'"
            >
              {{ day.total ? `${day.total}h` : '0h' }}
            </span>
          </template>
        </TabBar>

        <div class="flex items-center justify-between gap-3 bg-field-deep/60 px-4 py-2.5">
          <p class="text-sm text-blue-100">
            <span class="tabular font-semibold text-white">{{ weekTotal }}</span>
            of {{ fullWeekHours }} hours this week
          </p>
          <!-- Only away from this week: on it, the control would do nothing. -->
          <button
            v-if="monday !== mondayOf(today())"
            class="cursor-pointer text-sm font-medium text-signal hover:underline"
            type="button"
            @click="thisWeek"
          >
            This week
          </button>
        </div>
      </section>

      <!-- Desktop: the month strip above is the one week navigator and
           carries the week's status (ED-12), so this row only names the week
           and holds the week-level action. -->
      <div class="hidden lg:mb-4 lg:flex lg:items-center lg:justify-between lg:gap-4">
        <h2 class="type-section text-ink-gray-9">
          Week of {{ formatDateRange(monday, accepted?.week_end) }}
        </h2>
        <Button
          v-if="!isReadOnly"
          variant="outline"
          :loading="previousWeek.loading"
          :disabled="!projectsLoaded"
          @click="startCopyPreviousWeek"
        >
          Copy last week
        </Button>
      </div>

      <!-- Plan 2026-10-05-001 U5 (R1): one banner, tinted by state, with
           that state's action as the primary button. Phone and desktop share
           this block. -->
      <div
        v-if="banner"
        class="mt-4 flex flex-col gap-3 rounded-lg p-3 text-sm sm:flex-row sm:items-center sm:justify-between lg:mt-0"
        :class="banner.tone"
        :role="banner.role || 'status'"
        data-testid="week-banner"
      >
        <div class="min-w-0 space-y-0.5">
          <p class="font-semibold">
            {{ banner.title }}
          </p>
          <p v-if="banner.quote">
            &ldquo;{{ banner.quote }}&rdquo;
          </p>
          <p v-if="banner.body">
            {{ banner.body }}
          </p>
          <p v-if="banner.note">
            {{ banner.note }}
          </p>
        </div>
        <Button
          v-if="banner.action"
          class="shrink-0"
          variant="solid"
          theme="blue"
          :loading="banner.action.loading"
          @click="banner.action.run"
        >
          {{ banner.action.label }}
        </Button>
      </div>

      <div
        class="mt-4"
        :role="isDesktop ? undefined : 'tabpanel'"
        :aria-labelledby="isDesktop ? undefined : `timesheet-day-tab-${selectedDate}`"
      >
        <WeekGrid
          :lines="lines"
          :projects="projects.data || []"
          :projects-loaded="projectsLoaded"
          :days="days"
          :selected-date="selectedDate"
          :full-week-hours="fullWeekHours"
          :read-only="isReadOnly"
          @add-line="addLine"
          @remove-line="removeLine"
          @set-hours="setHours"
          @update-line="updateLine"
          @set-note="setNote"
          @copy-day="copyDay"
        />
      </div>

      <!-- Copy last week is a phone action too; there it belongs under the
           day's rows rather than in a toolbar the phone does not have. -->
      <div
        v-if="!isReadOnly"
        class="mt-3 lg:hidden"
      >
        <Button
          variant="subtle"
          class="w-full"
          :loading="previousWeek.loading"
          :disabled="!projectsLoaded"
          @click="startCopyPreviousWeek"
        >
          Copy last week
        </Button>
      </div>

      <p
        v-if="copyNote"
        class="surface-inset mt-3 p-3 text-sm text-ink-gray-7"
        role="status"
        data-testid="copy-note"
      >
        {{ copyNote }}
      </p>
    </AsyncState>

    <ul
      v-if="issues.length && !isReadOnly"
      class="surface-inset mt-3 space-y-1 p-3 text-sm text-ink-gray-7"
    >
      <li
        v-for="issue in issues"
        :key="issue"
      >
        {{ issue }}
      </li>
    </ul>

    <p
      v-if="error"
      class="surface-alert mt-3 p-3 text-sm"
      role="alert"
    >
      {{ error }}
    </p>

    <!-- Phone (U9, EP-02): the month is one summary row under the day,
         never above it; the daily visit opens on today's editor. -->
    <MonthOverview
      v-if="!isDesktop"
      ref="monthSummary"
      collapsible
      :monday="monday"
    />

    <!-- `.action-bar` (index.css) sits above the phone tab bar and inside the
         safe area. This bar used to be `sticky bottom-0`, which put Submit
         *underneath* the fixed tab bar at 360px -- the primary action on the
         page was unreachable without scrolling past the end of the document
         (P2-U3 scenario 2). -->
    <div
      v-if="!isReadOnly"
      class="action-bar flex items-center gap-3"
    >
      <p class="min-w-0 flex-1 truncate text-sm text-ink-gray-6">
        <!-- The approver is named where there is room for the sentence; on
             a phone the bar carries the save state and two buttons. -->
        <span
          v-if="approverName"
          class="hidden lg:inline"
        >Goes to {{ approverName }} for approval.</span>
        <span v-if="savedLabel"> {{ savedLabel }}</span>
      </p>
      <Button
        variant="subtle"
        :loading="save.loading"
        :disabled="!canWrite"
        @click="saveDraft"
      >
        Save
      </Button>
      <Button
        variant="solid"
        theme="blue"
        :loading="submitting"
        :disabled="!canWrite"
        @click="submitWeek"
      >
        {{ workflowState === 'Sent Back' ? 'Send again' : 'Submit week' }}
      </Button>
    </div>

    <Dialog
      v-model="confirmChange"
      :options="{ title: 'Ask to change this week?' }"
    >
      <template #body-content>
        <!-- Send request is in the dialog's actions slot, so it submits by
             `form` id. -->
        <form
          id="timesheet-change-form"
          ref="changeForm"
          novalidate
          @submit.prevent="sendChangeRequest"
        >
          <p class="text-sm text-ink-gray-7">
            Tell {{ approverName || 'your manager' }} what should change. They
            decide; if they accept, the week comes back to you as a draft.
          </p>
          <FormControl
            v-model="changeComment"
            class="mt-2"
            type="textarea"
            label="What should change"
            placeholder="What is wrong, and what it should say instead"
            required
            aria-required="true"
            v-bind="changeAria('comment')"
          />
          <p
            v-if="changeErrors.comment || (changeCommentShort && changeComment)"
            :id="changeErrorId('comment')"
            class="mt-1 text-sm"
            :class="changeErrors.comment ? 'text-ink-red-4' : 'text-ink-gray-6'"
          >
            {{ changeErrors.comment || 'A little more, please — at least ten characters.' }}
          </p>
        </form>
      </template>
      <template #actions>
        <div class="flex justify-end gap-2">
          <Button
            variant="subtle"
            @click="confirmChange = false"
          >
            Keep the week as it is
          </Button>
          <Button
            variant="solid"
            theme="blue"
            type="submit"
            form="timesheet-change-form"
            :aria-disabled="raisingChange ? 'true' : undefined"
            :aria-busy="raisingChange ? 'true' : undefined"
          >
            {{ raisingChange ? 'Sending…' : 'Send request' }}
          </Button>
        </div>
      </template>
    </Dialog>

    <Dialog
      v-model="confirmCopy"
      :options="{ title: 'Replace this week?' }"
    >
      <template #body-content>
        <p class="text-sm text-ink-gray-7">
          This week already has hours in it. Copying the week of
          {{ formatDate(previousMonday) }} replaces them.
        </p>
      </template>
      <template #actions>
        <div class="flex justify-end gap-2">
          <Button
            variant="subtle"
            @click="confirmCopy = false"
          >
            Keep what's here
          </Button>
          <Button
            variant="solid"
            theme="blue"
            @click="copyPreviousWeek"
          >
            Replace
          </Button>
        </div>
      </template>
    </Dialog>
  </div>
</template>
