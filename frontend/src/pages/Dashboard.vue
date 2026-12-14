<script setup>
import { computed, ref, watch } from 'vue'
import { createResource } from 'frappe-ui'
import AsyncState from '@/components/AsyncState.vue'
import CheckInSheet from '@/components/CheckInSheet.vue'
import Icon from '@/components/Icon.vue'
import WeekSpine from '@/components/WeekSpine.vue'
import NeedsYou from '@/components/NeedsYou.vue'
import QuickActions from '@/components/QuickActions.vue'
import Celebrations from '@/components/Celebrations.vue'
import { apiRequest } from '@/lib/api'
import { notify } from '@/lib/notify'
import { formatLongDate, today } from '@/lib/dates'
import { session } from '@/lib/session'
import { useToday } from '@/lib/useToday'

// An HR or System Manager with no Employee record ('desk-only') has no
// personal dashboard -- `get_dashboard` is scoped to the caller's Employee
// and would refuse -- so Home becomes a way into the pages their roles do
// open, and to Desk. The router has already resolved the session.
const deskOnly = computed(() => session.status === 'desk-only')
const adminAreas = computed(() =>
  [
    { label: 'People', to: '/people', icon: 'peopleSearch', show: session.canSeePeople },
    { label: 'Organisation', to: '/organisation', icon: 'organisation', show: session.canSeeOrganisation },
    { label: 'Projects', to: '/projects', icon: 'folder', show: session.canSeeProjects },
    { label: 'Reports', to: '/reports', icon: 'reports', show: session.canRunReports },
    { label: 'Settings', to: '/settings', icon: 'settings', show: session.canConfigure || session.canAdminPortal },
  ].filter((area) => area.show),
)

const dashboard = createResource({
  url: 'helixhr.api.get_dashboard',
  auto: !deskOnly.value,
})

const employee = computed(() => dashboard.data?.employee)
// R6 wants name, designation, department, manager and location on the home
// screen. They ride one line rather than a stack: on a screen whose job is
// "what needs me", who you are is orientation, not the headline.
const identityLine = computed(() => {
  const e = employee.value
  if (!e) return ''
  return [
    e.designation,
    e.department,
    e.manager_name ? `Reports to ${e.manager_name}` : null,
    e.branch,
  ]
    .filter(Boolean)
    .join(' · ')
})
const week = computed(() => dashboard.data?.week)
const needsYou = computed(() => dashboard.data?.needs_you?.items || [])
const needsYouMore = computed(() => dashboard.data?.needs_you?.more || 0)
const needsYouWaiting = computed(() => dashboard.data?.needs_you?.waiting || [])
const needsYouWaitingMore = computed(() => dashboard.data?.needs_you?.waiting_more || 0)
const needsYouDecided = computed(() => dashboard.data?.needs_you?.decided || [])
const needsYouDecidedMore = computed(() => dashboard.data?.needs_you?.decided_more || 0)
// P2-R25. `get_dashboard` names the sections that failed rather than letting
// a null pass for "nothing recorded yet" -- one broken reference rail must
// not make the rest of the page look empty, and it must be labelled as
// broken with a way to try again.
const attendanceFailed = computed(() =>
  (dashboard.data?.failed_sections || []).includes('attendance_this_month'),
)
// P4-U9. HR manages the policy-link catalogue in Desk (`HelixHR Document
// Link`), so the rail shows the first few and /documents holds the rest and
// the search. Title only: the rail is narrow, and the full record --
// description, destination host, PDF flag -- is what the page is for.
const links = computed(() => dashboard.data?.documents?.items || [])
const linksMore = computed(() => dashboard.data?.documents?.more || 0)
const linksTotal = computed(() => links.value.length + linksMore.value)
const linksFailed = computed(() => (dashboard.data?.failed_sections || []).includes('documents'))
const celebrationsFailed = computed(() =>
  (dashboard.data?.failed_sections || []).includes('celebrations'),
)
// P4-R14. Hidden on a genuinely quiet month -- a rail slot saying "nobody has
// a birthday" is noise. A *failed* read is not a quiet month, which is why the
// visibility test asks about `celebrationsFailed` too: `AsyncState`'s own
// header names "a failed request rendered as its empty state" as the bug it
// exists to prevent (P2-AE8).
const birthdays = computed(() => dashboard.data?.celebrations?.birthdays || [])
const anniversaries = computed(() => dashboard.data?.celebrations?.anniversaries || [])
const hasCelebrations = computed(() => birthdays.value.length + anniversaries.value.length > 0)
const leaveTypeEntries = computed(() => Object.entries(dashboard.data?.leave_balances || {}))
const attendanceEntries = computed(() => Object.entries(dashboard.data?.attendance_this_month || {}))
// Both rails used to render entry[0] as though it were the whole story: the
// attendance figure printed its count with the status key thrown away, and a
// person holding three leave types saw one balance presented as their total.
const leadLeave = computed(() => leaveTypeEntries.value[0] || null)
const otherLeaveCount = computed(() => Math.max(0, leaveTypeEntries.value.length - 1))
// ED-11 / MH-23: the figure names itself. Days present lead when there are
// any; otherwise the largest count, labelled as what it counts -- "10" under
// "Attendance" read as ten days attended when it meant ten holidays.
const leadAttendance = computed(() => {
  const present = attendanceEntries.value.find(([status]) => status === 'Present')
  const entries = attendanceEntries.value.toSorted((a, b) => b[1] - a[1])
  return present || entries[0] || null
})
const ATTENDANCE_FIGURE = {
  Present: 'Days present',
  Absent: 'Days absent',
  'Half Day': 'Half days',
  'On Leave': 'Days on leave',
  'Work From Home': 'Days worked from home',
  Holiday: 'Holidays',
}

// EP-10. Check in from Home in two taps: this chip, then the sheet's own
// button. Drawn only where HR Settings allows portal check-in (the
// bootstrap's `mobile_checkin`, false with no Employee). The sheet is the
// Attendance page's, unchanged: it asks for a location when it opens. What
// it needs to know -- whether a punch is possible now, and which one -- is
// read live on the tap, never on page load, from the same server answer the
// Attendance strip renders.
const checkinLoading = ref(false)
const checkinOpen = ref(false)
const checkinLogType = ref('IN')
const checkinNote = ref('')
async function startCheckin() {
  if (checkinLoading.value) return
  checkinNote.value = ''
  checkinLoading.value = true
  const day = today()
  try {
    // A plain request rather than a resource: a failed read must not fall
    // back to an earlier answer and offer a stale punch type.
    const data = await apiRequest({
      url: 'helixhr.api.get_my_attendance',
      params: { from_date: day, to_date: day },
      method: 'GET',
    })
    const state = data?.checkin
    if (state?.enabled) {
      checkinLogType.value = state.next_log_type || 'IN'
      checkinOpen.value = true
    } else {
      checkinNote.value = state?.reason || "Check-in isn't open right now."
    }
  } catch {
    checkinNote.value = "We couldn't check your shift. Try again."
  } finally {
    checkinLoading.value = false
  }
}
function onPunched() {
  notify.success(checkinLogType.value === 'OUT' ? 'Checked out' : 'Checked in')
}
const checkinFixRoute = computed(() => ({ name: 'Attendance', query: { fix: todayIso.value } }))

// The header date and the Fix-a-day link follow the company calendar and
// move on when the app is resumed the next day.
const todayIso = useToday()
const todayLabel = computed(() => formatLongDate(todayIso.value))
// The date moved on, so what the page shows for "today" is yesterday's too.
watch(todayIso, () => {
  if (!deskOnly.value) dashboard.reload()
})
</script>

<template>
  <!--
    P2-U3 / P2-R23. The whole page body is one async region, and that is the
    fix for the U0 baseline's CLS of 0.8431.

    Every element below reads from the same `get_dashboard` response, but they
    used to be painted *before* it arrived, each with its own inline loading
    branch: a one-line header skeleton that resolved into three lines, a
    seven-bar spine skeleton that resolved 25px taller, and a two-row queue
    skeleton that resolved into up to eight rows (`_QUEUE_LIMIT` in
    helixhr/api.py). Each of those grew in place and shoved the rail and the
    quick actions below it down by 210px in one frame, ~1.5s after first
    paint. Measured attribution: one layout-shift entry, value 0.8377,
    naming this grid, the spine section, the aside and the quick-actions
    section.

    Painting the skeleton and the content as *alternative* subtrees of one
    region means nothing that has already been laid out ever moves: the
    skeleton nodes are removed and the content nodes are new, and neither is
    an "unstable element". Re-measured on the same pinned U0 profile and
    fixture set after this change: 0.0002.
  -->
  <section
    v-if="deskOnly"
    data-portal-state="desk-only"
  >
    <header class="mb-4 flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
      <h1 class="type-page-title font-heading text-ink-gray-9">
        {{ session.user }}
      </h1>
      <p class="text-sm text-ink-gray-6">
        {{ todayLabel }}
      </p>
      <p class="w-full text-sm text-ink-gray-5">
        Signed in without an Employee record, so leave, timesheets and payslips are not shown.
      </p>
    </header>

    <div class="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
      <router-link
        v-for="area in adminAreas"
        :key="area.to"
        :to="area.to"
        class="flex min-h-14 cursor-pointer items-center gap-3 rounded-xl bg-surface-white px-4 py-3 font-medium text-ink-gray-8 shadow-sm hover:bg-surface-gray-2"
      >
        <Icon :name="area.icon" />
        {{ area.label }}
      </router-link>
      <a
        v-if="session.deskUrl"
        :href="session.deskUrl"
        class="flex min-h-14 cursor-pointer items-center gap-3 rounded-xl bg-blue-700 px-4 py-3 font-medium text-white hover:bg-blue-800"
      >
        <Icon name="chevronRight" />
        Open Desk
      </a>
    </div>
  </section>

  <AsyncState
    v-else
    section="dashboard"
    :resource="dashboard"
    :empty="false"
  >
    <template #skeleton>
      <!-- Shaped like the page it stands in for, so the region reserves
           roughly the room the answer needs rather than a token strip. -->
      <div class="space-y-5">
        <div class="h-7 w-56 animate-pulse rounded bg-surface-gray-2" />
        <div class="h-44 animate-pulse rounded-xl bg-field/10" />
        <div class="space-y-2">
          <div
            v-for="n in 3"
            :key="n"
            class="h-20 animate-pulse rounded bg-surface-gray-2"
          />
        </div>
      </div>
    </template>

    <div>
      <!-- Identity is one line, not a hero block: on a screen whose job is
           "what needs me", the person's own name is the least urgent thing on
           it. Designation, department and manager stay here but small; the
           profile page is where you go to read them. -->
      <header class="mb-4 flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <!-- MH-14 / HR-19: the page-title role every other page uses. -->
        <h1 class="type-page-title font-heading text-ink-gray-9">
          {{ employee?.employee_name }}
        </h1>
        <p class="text-sm text-ink-gray-6">
          {{ todayLabel }}
        </p>
        <!-- The identity line belongs to the name above it; the check-in chip
             is an action and sits after both. -->
        <p
          v-if="identityLine"
          class="w-full text-sm text-ink-gray-5"
        >
          {{ identityLine }}
        </p>
        <div
          v-if="session.mobileCheckin"
          class="mt-2 flex w-full flex-wrap items-center gap-x-3 gap-y-1"
        >
          <button
            type="button"
            class="inline-flex min-h-11 cursor-pointer items-center gap-2 rounded-full border border-outline-gray-2 bg-surface-white px-4 text-sm font-medium text-ink-gray-8 transition-colors duration-200 hover:border-blue-600 hover:text-blue-700 disabled:cursor-wait disabled:opacity-60"
            :disabled="checkinLoading"
            :aria-busy="checkinLoading ? 'true' : undefined"
            @click="startCheckin"
          >
            <Icon
              name="pin"
              size="h-4 w-4"
              class="shrink-0"
            />
            Check in / Check out
          </button>
          <p
            class="text-sm text-ink-gray-6"
            aria-live="polite"
          >
            {{ checkinNote }}
          </p>
        </div>
      </header>

      <WeekSpine
        class="mb-5"
        :week="week"
      />

      <div class="grid grid-cols-1 gap-6 lg:grid-cols-3">
        <div class="lg:col-span-2">
          <NeedsYou
            :items="needsYou"
            :more="needsYouMore"
            :waiting="needsYouWaiting"
            :waiting-more="needsYouWaitingMore"
            :decided="needsYouDecided"
            :decided-more="needsYouDecidedMore"
            :week-hours="week?.total_hours || 0"
            :timesheet-state="week?.timesheet_state"
          />

          <!-- P2-U4 / P4-U8. The quick actions belong to the column that
               holds the work, not to the page foot. Below both columns they
               sat under the tallest one -- and because a grid row is as tall
               as its tallest cell, a busy rail pushed them several hundred
               pixels down the page and left that height as empty paper
               beside the queue. -->
          <QuickActions class="mt-6" />
        </div>

        <!-- Reference numbers, deliberately demoted to a rail: they are what
             someone consults, not what they came to act on. -->
        <aside
          class="space-y-2"
          aria-label="Your numbers"
        >
          <router-link
            to="/leave"
            class="surface-card elev-1 group flex min-h-11 cursor-pointer items-center justify-between gap-3 p-3 transition-colors duration-200 hover:border-blue-600"
          >
            <span class="min-w-0">
              <span class="block text-sm text-ink-gray-6">Leave left</span>
              <span class="block truncate text-xs text-ink-gray-5">
                <template v-if="leadLeave">
                  {{ leadLeave[0] }}<template v-if="otherLeaveCount">
                    · +{{ otherLeaveCount }} more
                  </template>
                </template>
                <template v-else>Nothing allocated yet</template>
              </span>
            </span>
            <span
              v-if="leadLeave"
              class="tabular font-heading text-2xl font-semibold text-ink-gray-9"
            >{{ leadLeave[1].balance_leaves }}</span>
            <Icon
              v-else
              name="chevronRight"
              size="h-4 w-4"
              class="text-ink-gray-4 group-hover:text-blue-700"
            />
          </router-link>

          <AsyncState
            v-if="leadAttendance || attendanceFailed"
            section="attendance"
            :resource="dashboard"
            :loading="false"
            :error="attendanceFailed ? { section: 'attendance_this_month' } : null"
            :empty="false"
          >
            <template #error-title>
              We couldn't load your attendance
            </template>
            <router-link
              to="/attendance"
              class="surface-card elev-1 group flex min-h-11 cursor-pointer items-center justify-between gap-3 p-3 transition-colors duration-200 hover:border-blue-600"
            >
              <span class="min-w-0">
                <span class="block text-sm text-ink-gray-6">Attendance</span>
                <span class="block truncate text-xs text-ink-gray-5">
                  {{ ATTENDANCE_FIGURE[leadAttendance[0]] || leadAttendance[0] }} this month
                </span>
              </span>
              <span class="tabular font-heading text-2xl font-semibold text-ink-gray-9">
                {{ leadAttendance[1] }}
              </span>
            </router-link>
          </AsyncState>

          <AsyncState
            v-if="links.length || linksFailed"
            section="documents"
            :resource="dashboard"
            :loading="false"
            :error="linksFailed ? { section: 'documents' } : null"
            :empty="false"
          >
            <template #error-title>
              We couldn't load your documents
            </template>
            <!-- The rail is a way in, not a copy of /documents: five titles,
                 then the page. Bounded for the same reason the celebrations
                 band is -- HR adds this catalogue in Desk and it has no
                 ceiling, while this column's height is shared with the
                 column beside it. Hidden when there is nothing to show,
                 which is the rule the rest of the rail follows. -->
            <section
              class="surface-card elev-1 p-3"
              aria-labelledby="dashboard-documents-heading"
            >
              <h2
                id="dashboard-documents-heading"
                class="font-heading text-base font-semibold text-ink-gray-9"
              >
                Documents
              </h2>

              <ul class="mt-1">
                <li
                  v-for="link in links"
                  :key="link.name"
                >
                  <!-- The design system's compact-row idiom: `min-h-11` gives
                       the target its real 44px box and `-my-2` takes exactly
                       that back, so the row keeps its density. -->
                  <a
                    :href="link.url"
                    target="_blank"
                    rel="noopener noreferrer"
                    class="-my-2 flex min-h-11 items-center justify-between gap-2 py-2"
                  >
                    <span class="min-w-0 truncate text-sm text-ink-gray-7">{{ link.title }}</span>
                    <Icon
                      name="chevronRight"
                      size="h-4 w-4"
                      class="shrink-0 text-ink-gray-4"
                    />
                  </a>
                </li>
              </ul>

              <router-link
                to="/documents"
                class="mt-1 inline-flex min-h-11 items-center text-sm font-medium text-blue-700 hover:underline"
              >
                {{ linksMore ? `All ${linksTotal} documents` : 'All documents' }}
              </router-link>
            </section>
          </AsyncState>
        </aside>
      </div>

      <!-- Celebrations sit below the columns, at full width, for two reasons
           that are both geometry. One card holding both groups grew without
           limit with the size of the company -- a month with six birthdays
           and six anniversaries made this region several hundred pixels
           taller than the column beside it, and a grid row is as tall as its
           tallest cell. And two cards side by side need the page's width:
           inside the rail they would be about 150px each, too narrow for a
           name and a date. Five rows per card plus an in-place disclosure
           keeps the height independent of headcount (P4-R14). -->
      <AsyncState
        v-if="hasCelebrations || celebrationsFailed"
        class="mt-6"
        section="celebrations"
        :resource="dashboard"
        :loading="false"
        :error="celebrationsFailed ? { section: 'celebrations' } : null"
        :empty="false"
      >
        <template #error-title>
          We couldn't load this month's celebrations
        </template>
        <Celebrations
          :birthdays="birthdays"
          :anniversaries="anniversaries"
        />
      </AsyncState>

      <!-- Mounted with the chip and kept closed, like on Attendance: it asks
           for a location when it *opens*, and opening it is a tap (P3-R6). -->
      <CheckInSheet
        v-if="session.mobileCheckin"
        v-model="checkinOpen"
        :log-type="checkinLogType"
        :fix-a-day-to="checkinFixRoute"
        @punched="onPunched"
      />
    </div>
  </AsyncState>
</template>
